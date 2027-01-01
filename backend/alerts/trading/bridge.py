"""Fenced bridge session and write-ahead dispatch. No resend of uncertain calls."""

import secrets
from decimal import Decimal

from sqlalchemy import select

from ..storage import now_ms
from . import models as m
from .domain import ACTIVE, FRESH_MS, TERMINAL, blockers, check_intent, digest, fail
from .service import event


def connect(db, acct, token):
    if not secrets.compare_digest(acct.token_hash, digest_token(token)):
        fail("FORBIDDEN", "Invalid bridge credential")
    if acct.observed_at and now_ms() - acct.observed_at < 20_000:
        fail("BRIDGE_BUSY", "An executor is already connected; wait for its session to expire")
    acct.generation += 1
    # Once dispatched, absence of a receipt cannot prove that the broker did nothing.
    for cmd in db.scalars(select(m.Command).where(m.Command.account_id == acct.id,
                             m.Command.state.in_({"dispatched", "executing"}))):
        cmd.state = "unknown"
        cmd.updated_at = now_ms()
        event(db, acct, "command_unknown", {"reason": "executor_reconnected"}, command_id=cmd.id, plan_id=cmd.plan_id)
    acct.observed_at = now_ms()
    acct.sequence = 0
    return acct.generation


def digest_token(token):
    import hashlib
    return hashlib.sha256(token.encode()).hexdigest()


def fence(acct, generation):
    if generation != acct.generation:
        fail("STALE_EXECUTOR", "Executor generation has been superseded")


def sync(db, acct, generation, snapshot, *, sessions=None):
    fence(acct, generation)
    if any(acct.identity.get(k) != v for k, v in snapshot.identity.model_dump().items()):
        fail("IDENTITY_MISMATCH", "Broker/server/login/environment/currency/terminal must match binding")
    if snapshot.sequence <= acct.sequence:
        fail("SNAPSHOT_SEQUENCE", "Snapshot is old or repeated")
    if not 0 <= now_ms() - snapshot.captured_at <= 15_000:
        fail("SNAPSHOT_STALE", "Snapshot capture time must be recent UTC")
    from .workflow_actions import WORKFLOW_FORMAT
    incoming = snapshot.model_dump(mode="json", exclude_none=False)
    # Server-owned stamp: clients cannot declare the gateway's reader version.
    incoming["gateway_workflow"] = WORKFLOW_FORMAT
    from . import broker_sessions
    broker_sessions.sync(db, acct, incoming, sessions)
    broker_sessions.carry_halts(acct,incoming)
    if acct.snapshot.get("opening_fee_rates"):
        incoming["opening_fee_rates"]=acct.snapshot["opening_fee_rates"]
    broker_sessions.retain_quotes(acct,incoming,generation)
    # Pydantic defaults serve old UI readers, but missing fees are not zero.
    for collection in ("orders", "history"):
        for raw, order in zip(getattr(snapshot, collection), incoming[collection], strict=True):
            for field in {"commission", "profit", "swap"} - raw.model_fields_set:
                order.pop(field, None)
    minutes = incoming.pop("btc_minutes", [])
    batches = incoming.pop("mt4_minutes", {})
    if minutes:
        batches["BTCUSD"] = minutes
    if batches and "dukascopy" in acct.identity["broker"].lower() and incoming["broker_online"]:
        from ..config import settings
        from .btc_feed import save_minutes

        for symbol, rows in batches.items():
            if symbol in incoming["quotes"]:
                save_minutes(db, acct.id, rows, incoming["captured_at"], symbol,
                             recover=acct.identity["environment"] == "demo" and
                             acct.id in settings.oms_gateway_accounts and
                             f"{acct.id}:{symbol}" in settings.oms_recovery_pairs)
    # Floating profit changes every tick. Reconcile only structural/snapshot coverage changes.
    def inventory(snap):
        return [(o["ticket"], o.get("open_time") or o["broker_time"], o.get("comment"),
                 o["status"], o["lots"], o["sl"], o["tp"], o["open_price"], o.get("expiration"),o.get("commission"))
                for o in snap.get("orders", [])]

    receipt_pending = acct.snapshot.get("reconcile_next_snapshot")
    conflict_reasons = {v.get("reason") for v in acct.snapshot.get("protection_conflicts", {}).values()}
    wait_for_fx = "fill_fx_unavailable" in conflict_reasons
    wait_for_contract = bool({"contract_unavailable", "fill_account_risk_unknown"} & conflict_reasons)
    if isinstance(receipt_pending, dict) and incoming["captured_at"] <= receipt_pending["at"]:
        fact = receipt_pending["order"]
        collection = "orders" if fact["status"] in {"pending", "position"} else "history"
        from .domain import order_hash

        if not any(order_hash(o) == order_hash(fact) for o in incoming[collection] if o["ticket"] == fact["ticket"]):
            incoming["reconcile_next_snapshot"] = receipt_pending
    if isinstance(receipt_pending, dict) and receipt_pending.get("protection_modify"):
        from .domain import order_hash

        fact = receipt_pending["order"]
        current = next((o for o in incoming["orders"] if o["ticket"] == fact["ticket"]), None)
        closed = any(o["ticket"] == fact["ticket"] and o.get("open_time") == fact.get("open_time")
                     and o["symbol"] == fact["symbol"] and o["status"] == "closed"
                     for o in incoming["history"])
        if (not incoming["complete"] or incoming["errors"] or not incoming["broker_online"]
                or (not closed and not current)):
            incoming["reconcile_next_snapshot"] = receipt_pending
        elif current and order_hash(current) == order_hash(fact) and receipt_pending.get("command_id"):
            cmd = db.get(m.Command, receipt_pending["command_id"])
            if cmd and cmd.account_id == acct.id and cmd.state == "succeeded":
                cmd.result = {**cmd.result, "snapshot_confirmed_at": incoming["captured_at"]}
    if (not acct.sequence or receipt_pending or (wait_for_fx and incoming.get("usd_chf_quote") != acct.snapshot.get("usd_chf_quote")) or
            (wait_for_contract and incoming["instruments"] != acct.snapshot.get("instruments")) or inventory(acct.snapshot) != inventory(incoming) or
            any(acct.snapshot.get(k) != incoming.get(k) for k in ("history", "complete", "errors", "broker_online"))):
        from .reconciliation import record_snapshot

        record_snapshot(db, acct, incoming)
    if not acct.snapshot.get("legacy_links_checked") or not acct.sequence:
        from .positions import restore_missing_legacy_links
        restore_missing_legacy_links(db,acct)
    incoming["legacy_links_checked"]=True
    from .archive import capture
    same_coverage = acct.sequence and acct.snapshot.get("archive_started") and all(
        acct.snapshot.get(k) == incoming.get(k) for k in ("complete", "broker_online", "history_truncated", "errors"))
    capture(db, acct, incoming, acct.snapshot if same_coverage else {})
    if acct.snapshot.get("retry_settlement") or not same_coverage or receipt_pending or inventory(acct.snapshot)!=inventory(incoming) or acct.snapshot.get("history")!=incoming["history"]:
        from .positions import settle_broker_exits
        settle_broker_exits(db,acct,incoming)
    incoming["archive_started"] = True if incoming["complete"] and incoming["broker_online"] else acct.snapshot.get("archive_started", False)
    incoming.setdefault("protection_conflicts", acct.snapshot.get("protection_conflicts", {}))
    from .equity import observe
    observe(db, acct, incoming)
    if receipt_pending or inventory(acct.snapshot)!=inventory(incoming):
        from ..publication_wakeup import OMS_CHANNEL, notify
        notify(db, OMS_CHANNEL, acct.id)
    acct.snapshot = incoming
    acct.sequence = snapshot.sequence
    acct.observed_at = now_ms()
    if isinstance(receipt_pending,dict) and receipt_pending.get("direct_part") and not incoming.get("reconcile_next_snapshot"):
        from .direct_parts import advance
        advance(db,acct,receipt_pending["direct_part"])
    if any(o["status"] == "pending" for o in incoming["orders"]):
        for cmd in db.scalars(select(m.Command).where(
            m.Command.account_id == acct.id, m.Command.state == "unknown"
        )):
            verify_pending_expiry(db, acct, cmd)


def minute_early(identity, expected, actual):
    return (identity.get("environment") == "demo"
            and "dukascopy" in identity.get("broker", "").lower()
            and expected % 60000 == 0 and actual == expected - 60000)


def verify_pending_expiry(db, acct, cmd):
    """Recheck an MT4 expiry discrepancy against a newer exact broker snapshot."""
    from .schemas import Receipt

    snap = acct.snapshot
    prior = cmd.result or {}
    original = prior.get("order") or {}
    expected = cmd.payload.get("pending_until")
    early = bool(expected and minute_early(acct.identity, expected, original.get("expiration")))
    if (cmd.account_id != acct.id or cmd.state != "unknown" or cmd.payload.get("action") != "open"
            or prior.get("protection_violations") != ["pending_expiration_mismatch"]
            or prior.get("broker_verified") is not True or prior.get("journal_recovered") is not True
            or prior.get("intent_hash") != digest(cmd.payload) or original.get("status") != "pending"
            or not expected or (not early and original.get("expiration") != expected + 1000)
            or not snap.get("complete") or snap.get("errors") or not snap.get("broker_online")
            or snap.get("reconcile_next_snapshot") or not snap.get("captured_at")
            or not 0 <= now_ms() - snap["captured_at"] <= FRESH_MS or expected <= now_ms()):
        return
    if snap["captured_at"] <= cmd.updated_at:
        # Replayed journal receipts repeatedly touch updated_at after each snapshot.
        if not early or not db.scalar(select(m.Event.id).where(
            m.Event.command_id == cmd.id, m.Event.account_id == acct.id,
            m.Event.kind == "command_unknown", m.Event.observed_at < snap["captured_at"]
        ).limit(1)):
            return
    orders = [o for o in snap["orders"] if o["ticket"] == original["ticket"]]
    if len(orders) != 1 or orders[0].get("expiration") != expected - (60000 if early else 0):
        return
    current = orders[0]
    if not original.get("open_time") or any(
        current.get(k) != original.get(k)
        for k in ("symbol", "order_type", "open_time", "comment", "status", "lots", "open_price", "sl", "tp")
    ):
        return
    evidence = {k: v for k, v in prior.items() if k != "protection_violations"}
    evidence.update(order=current, journal_order=original, expiry_verified_at=snap["captured_at"])
    receipt(db, acct, acct.generation, Receipt(command_id=cmd.id, state="succeeded", evidence=evidence))


def recheck_entry(db, acct, cmd, rev):
    from .inputs import candle_capture_sample
    from .schemas import PlanSpec

    spec = PlanSpec.model_validate(rev.spec)
    from .entry_preparation import check_stop_account
    check_stop_account(acct, spec, admission=False)
    if (spec.steps and spec.steps[0].condition.signal and spec.steps[0].condition.signal.trend_pending_v1
            and not cmd.step_id.startswith("si_")
            and cmd.payload["action"] == "modify" and cmd.payload.get("price")):
        from .candle_pending import recheck_modify
        recheck_modify(db, acct, cmd, spec, now_ms())
        return
    if spec.schema_version == 2:
        from .scale_engine import dispatch as dispatch_scale
        if dispatch_scale(db,acct,cmd,spec):
            return
        from .group_risk import check_dispatch
        if not spec.steps or not spec.steps[0].initial_stop_v1 or cmd.step_id in {s.id for s in spec.steps if s.module=="add"}:
            check_dispatch(db,acct,db.get(m.Plan,cmd.plan_id),cmd,spec)
        if any(s.module == "add" and s.id == cmd.step_id for s in spec.steps):
            return
    at = now_ms()
    if (spec.steps and spec.steps[0].condition.signal and spec.steps[0].condition.signal.trend_pending_v1
            and cmd.payload["action"] == "open"):
        from .order_target import logical_entry
        from .trend_pending import recheck
        if not logical_entry(db, rev, cmd):
            fail("RECONCILIATION_REQUIRED", "趋势线委托与当前入场记录不一致")
        plan = db.get(m.Plan, cmd.plan_id)
        recheck(db, acct, plan, spec, cmd, at)
        if spec.steps[0].initial_stop_v1:
            check_dispatch(db, acct, plan, cmd, spec)
        return
    if spec.opening_policy and cmd.step_id == spec.steps[0].id:
        from .entry_preparation import prepared
        from .opening_execution import adjust_dispatch
        plan = db.get(m.Plan, cmd.plan_id)
        adjust_dispatch(db, acct, plan, spec, prepared(db,plan), cmd, at)
    if spec.steps and spec.steps[0].initial_stop_v1:
        from .candle_stop import recheck
        recheck(db,acct,db.get(m.Plan,cmd.plan_id),spec,cmd,at)
        check_dispatch(db,acct,db.get(m.Plan,cmd.plan_id),cmd,spec)
    if (spec.schema_version == 2 and not spec.split_entry and spec.steps and spec.steps[0].module == "entry"
            and not spec.steps[0].condition.capture and cmd.step_id == spec.steps[0].id
            and cmd.payload.get("order_type") in {"buy_limit", "buy_stop", "sell_limit", "sell_stop"}):
        from .entry_preparation import prepared
        from .entry_signal import check_pending_side
        approval = prepared(db, db.get(m.Plan, cmd.plan_id))
        if approval and approval.value.get("pending_policy") == "review_on_touch_v1":
            from .entry_session import require_pending
            require_pending(db, acct, spec.steps[0], at)
            check_pending_side(cmd.payload, acct.snapshot["quotes"].get(cmd.payload["symbol"]), at)
    if at >= (spec.entry_deadline or spec.expires_at):
        fail("PLAN_EXPIRED", "Entry deadline passed before dispatch")
    if spec.split_entry:
        from .entry_preparation import check_split_entry
        check_split_entry(db, acct, db.get(m.Plan, cmd.plan_id), spec, cmd.step_id, at)
    for step in spec.steps:
        if step.condition.signal and step.id == cmd.step_id:
            from .entry_signal import verify_source
            row = db.get(m.ConditionState, (cmd.plan_id, cmd.version, step.id))
            frozen = row.evidence.get("frozen_trigger") if row else None
            if step.intent.order_type in {"buy", "sell"} and (not frozen or not
                    frozen["observed_at"] <= at < frozen["execution_deadline"]):
                fail("ENTRY_WINDOW_MISSED", "无有效收盘信号")
            from .entry_quality import require_grant
            require_grant(db,acct,step,at,cmd.plan_id)
            verify_source(db, acct, step, at, frozen)
        if not step.condition.capture:
            continue
        row = db.get(m.ConditionState, (cmd.plan_id, cmd.version, step.id))
        evidence = row.evidence if row else {}
        prior = evidence.get("source") or {}
        if cmd.id == evidence.get("update_command_id") and evidence.get("pending_update"):
            prior = evidence["pending_update"]["source"]
        from .entry_signal import capture_sample, verify_source
        from .order_target import contract
        if step.condition.capture.trigger == "close":
            frozen = evidence.get("frozen_trigger")
            if not frozen or not frozen["observed_at"] <= at < frozen["execution_deadline"]:
                fail("ENTRY_WINDOW_MISSED", "等待获批收盘信号")
            verify_source(db, acct, step, at, frozen)
            return
        sample = candle_capture_sample(db, step.condition.capture, at=at)
        if step.condition.capture.entry_offset_v1 and not evidence.get("frozen_trigger"):
            from .entry_signal import check_capture_reference
            check_capture_reference(prior, sample)
        sample = capture_sample(step, contract(acct, step.intent), sample)
        side = step.intent.order_type.split("_")[0]
        from .entry_preparation import prepared
        preparation = prepared(db, db.get(m.Plan, cmd.plan_id))
        if preparation and sample["observed_at"] < sample["current_bar_start"]:
            fail("ANALYSIS_INPUT_PENDING", "等待当前周期报价")
        if preparation and (frozen := evidence.get("frozen_trigger")):
            if cmd.payload.get("order_type") != side:
                fail("CAPTURE_TRIGGERED", "首次突破已确认，旧挂单指令不得发出")
            quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
            if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
                fail("QUOTE_STALE", "等待券商报价")
            from .capture_management import verify_breakout
            verify_breakout(db, step, frozen, at)
            budget = Decimal(step.condition.capture.max_chase_atr) * Decimal(frozen["source"]["atr14"])
            execution = Decimal(quote["ask" if side == "buy" else "bid"])
            if abs(execution - Decimal(frozen["entry"])) > budget:
                fail("DEVIATION_LIMIT", "首次突破已超出批准追入范围")
            if abs(Decimal(sample["quote"]) - Decimal(quote["bid"])) > Decimal(step.intent.max_deviation):
                fail("ANALYSIS_INPUT_PENDING", "等待行情源与券商报价回到批准偏差内")
            if abs(execution - Decimal(cmd.payload["price"])) > Decimal(cmd.payload["max_deviation"]):
                fail("CAPTURE_REQUOTE", "仍在批准追入范围内，需要更新确定未发出的执行报价")
            return
        if preparation and evidence.get("status") == "needs_review":
            fail("CAPTURE_EVIDENCE_GAP", "缺少足够的连续行情来确认首次触发")
        from .capture_management import _reached
        if preparation and _reached(step, Decimal(sample["quote"]), cmd.payload["price"]):
            fail("ANALYSIS_INPUT_PENDING", "等待值守线程核对首次突破")
        if step.initial_stop_v1 or step.capture_fixed_sl:
            from .candle_stop import for_step
            sample["initial_sl"]=for_step(db,acct,step,at)["sl"]
        if any(prior.get(k) != sample.get(k) for k in
               ("reference_start", "reference_end", "entry", "initial_sl", "atr14", "revision_id")):
            fail("SOURCE_BINDING_CHANGED", "Capture reference changed before dispatch")


def _checked_command(db, acct, plan, rev, registered):
    """Only the detached candidate may change. Retire and replace atomically."""
    from .order_target import logical_entry

    first = (rev.spec.get("steps") or [{}])[0]
    if not (first.get("initial_stop_v1") and registered.payload["action"] == "open"
            and logical_entry(db, rev, registered)):
        recheck_entry(db, acct, registered, rev)
        return registered
    if ((first.get("condition") or {}).get("signal") or {}).get("trend_pending_v1"):
        recheck_entry(db, acct, registered, rev)
        return registered
    if registered.generation is not None or registered.state != "accepted":
        fail("RECONCILIATION_REQUIRED", "原指令可能已派发，请先核对")
    candidate = m.Command(**{c.name: getattr(registered, c.name)
                             for c in m.Command.__table__.columns})
    candidate.payload = registered.payload.copy()
    recheck_entry(db, acct, candidate, rev)
    if candidate.payload == registered.payload:
        registered.stop_calculation = getattr(candidate, "stop_calculation", None)
        return registered
    return candidate


def _publish_candidate(db, acct, plan, rev, registered, candidate):
    from .commands import register
    from .pending_entry import _state
    from .schemas import PlanSpec

    spec = PlanSpec.model_validate(rev.spec)
    step = spec.steps[0]
    at = now_ms()
    if at >= candidate.expires_at:
        fail("PLAN_EXPIRED", "重算期间已超过派发时限")
    with db.begin_nested():
        registered.state = "expired"
        registered.updated_at = at
        registered.result = {"reason": "SUPERSEDED_BEFORE_DISPATCH"}
        suffix = digest([registered.id, candidate.payload])[:24]
        new = register(db, acct, plan, spec, step, candidate.payload, at=at,
                       request_id="reprice:" + registered.id, command_step="reprice_" + suffix,
                       intent_hash=digest(candidate.payload), deadline=candidate.expires_at,
                       evidence={"supersedes": registered.id, **getattr(candidate, "stop_calculation", {})}, wait_before_send=True)
        _state(db, plan, step, {"entry_command_id": new.id})
        event(db, acct, "initial_stop_superseded",
              {"previous": registered.id, "sl": new.payload["sl"], "lots": new.payload["lots"]},
              command_id=new.id, plan_id=plan.id)
    return new


def _once_guard(db, cmd):
    if cmd.generation is not None or not cmd.step_id.startswith("trail_") or cmd.payload["action"] != "modify":
        return None
    proof = db.scalar(select(m.RuleRun.evidence).where(m.RuleRun.command_id == cmd.id,
                                                       m.RuleRun.account_id == cmd.account_id))
    if proof and proof.get("once_at") and proof.get("occurrence") == cmd.intent_hash:
        return proof
    return None


def _expire_queued(db, acct, cmd, at):
    cmd.state, cmd.updated_at = "expired", at
    if proof := _once_guard(db, cmd):
        from .protection import mark_missed

        mark_missed(db, acct, cmd.plan_id, cmd.version, proof["parent_step"], proof, command_id=cmd.id)


def dispatch(db, acct, generation):
    fence(acct, generation)
    # A reconnect starts a new sequence. Do not evaluate queued orders using
    # the previous executor's capabilities before this generation reports in.
    if acct.sequence == 0:
        return None
    if db.scalar(select(m.Command.id).where(m.Command.account_id == acct.id,
                       m.Command.state.in_({"unknown", "dispatched", "executing"}))):
        return None
    from .coordination import GUARD_WAITS, next_command
    cmd = next_command(db, acct)
    if not cmd:
        return None
    if cmd.expires_at <= now_ms():
        _expire_queued(db, acct, cmd, now_ms())
        return None
    plan = db.get(m.Plan, cmd.plan_id)
    from .entry_preparation import WAITABLE, prepared
    from .supervision import adds_risk, record, require_runtime

    preparation = prepared(db, plan)
    if plan.state in {"stopped", "transferred", "released", "completed", "archived"} or (plan.state == "paused_entries" and adds_risk(cmd.payload)):
        cmd.state = "rejected"
        cmd.result = {"reason": "plan_stopped_before_dispatch"}
        return None
    if preparation and blockers(acct, now_ms()):
        if cmd.payload["action"] == "open":
            record(db, plan, reason="EXECUTION_NOT_READY")
        return None
    rev = db.get(m.Revision, (cmd.plan_id, cmd.version))
    from ..capabilities.context import CapabilityError
    registered = cmd
    try:
        if plan.approved_version != cmd.version:
            fail("NOT_APPROVED", "Approved version changed")
        if plan.state=="direct":
            from .direct_parts import check
            check(db,acct,cmd,plan)
        if cmd.payload.get("ticket") and not cmd.payload.get("expected_identity"):
            from .commands import upgrade_target
            cmd.payload = upgrade_target(db,acct,plan,cmd.payload)
        if rev.spec.get("schema_version") == 2:
            from .revisions import verify_run
            verify_run(db, acct, cmd)
            if proof := _once_guard(db, cmd):
                from .protection import revalidate_guard
                if not revalidate_guard(db, acct, cmd, proof, now_ms()):
                    return None
        elif cmd.payload.get("ticket"):
            from .manual import check_approval
            from .schemas import PlanSpec
            step=next((s for s in PlanSpec.model_validate(rev.spec).steps if s.id==cmd.step_id),None)
            if step and step.intent.ticket:
                check_approval(db,acct,plan,step)
            else:
                from .positions import require_unclaimed
                require_unclaimed(db,acct,cmd.payload["ticket"],plan.id)
        from .pending_capabilities import ticket_identity
        if not ticket_identity(acct.snapshot):
            # Do not consume a queued protection or cancellation during a rolling upgrade.
            if not adds_risk(cmd.payload):
                return None
            fail("TERMINAL_UPGRADE_REQUIRED", "请先升级 MT4 桥和 EA，核对降风险能力")
        if adds_risk(cmd.payload):
            from .scale_engine import unresolved_quantity
            if unresolved_quantity(db, acct):
                fail("RECONCILIATION_REQUIRED", "账户有加仓余量待核对，暂停新增风险")
            require_runtime(db, rev.spec, acct.id)
            if rev.spec.get("entry_policy") and cmd.payload["action"] == "open" and cmd.payload["order_type"] in {"buy", "sell"}:
                fail("TOUCH_ONLY", "禁止计划市价入场")
            if not cmd.payload.get("gtc"):
                cmd = _checked_command(db, acct, plan, rev, cmd)
        from .touch import available_limit
        check_intent(acct, cmd.payload, now_ms(), risk_limit=available_limit(db,acct,plan,cmd.payload,rev.spec["max_account_risk_usd"]))
        if adds_risk(cmd.payload):
            from .entry_quality import dispatch_limit
            cmd.expires_at=dispatch_limit(db,acct,cmd,rev,now_ms())
    except CapabilityError as error:
        cmd = registered
        if error.code in GUARD_WAITS and (
                proof := _once_guard(db, cmd)):
            # Keep the single unsent reservation. Only a local precondition
            # may wait; a sent, unknown or broker-rejected command never retries.
            if (cmd.result or {}).get("waiting_guard") != error.code:
                cmd.result = {"waiting_guard": error.code}
                event(db, acct, "protection_waiting", {"reason": error.code, "step_id": proof["parent_step"],
                      "ticket": cmd.payload["ticket"]}, command_id=cmd.id, plan_id=cmd.plan_id,
                      key=f"guard-wait:{cmd.id}:{error.code}")
            return None
        if preparation and rev.spec.get("entry_policy") and error.code=="TREND_INVALIDATED":
            # Other GTC tickets may already be live. The batch owns terminal settlement.
            cmd.state, cmd.result, cmd.updated_at = "expired", error.result(), now_ms()
            event(db, acct, "command_expired", error.result(), command_id=cmd.id, plan_id=cmd.plan_id)
            return None
        if preparation and error.code in {"TREND_INVALIDATED", "TREND_MISSED"} and cmd.payload["action"] == "modify":
            preparation.value = {**preparation.value, "rolling_terminal": error.code}
            cmd.state, cmd.result, cmd.updated_at = "expired", error.result(), now_ms()
            return None
        if (preparation and error.code in {"TREND_INVALIDATED", "TREND_MISSED", "TREND_WINDOW_SHORT"}
                and cmd.payload["action"] == "open" and cmd.generation is None):
            from .schemas import PlanSpec
            from .trend_pending import consume
            cmd.state, cmd.result, cmd.updated_at = "expired", error.result(), now_ms()
            consume(db, acct, plan, PlanSpec.model_validate(rev.spec).steps[0], error.code)
            return None
        if (preparation and error.code in {"ENTRY_LEVEL_PASSED", "TREND_COVERAGE_UNKNOWN"} and cmd.generation is None
                and cmd.payload["action"] == "open" and
                ((rev.spec["steps"][0].get("condition") or {}).get("signal") or {}).get("trend_pending_v1")):
            cmd.state, cmd.result, cmd.updated_at = "expired", {"code": "CAPTURE_REQUOTE"}, now_ms()
            event(db, acct, "command_expired", error.result(), command_id=cmd.id, plan_id=cmd.plan_id)
            return None
        if preparation and error.code == "OPENING_ENDED":
            from .opening_execution import finish
            from .schemas import PlanSpec
            cmd.state, cmd.result, cmd.updated_at = "expired", error.result(), now_ms()
            finish(db, plan, acct, PlanSpec.model_validate(rev.spec), preparation.value["opening"])
            return None
        if preparation and error.code in {"CAPTURE_TRIGGERED", "CAPTURE_REQUOTE"}:
            cmd.state, cmd.result, cmd.updated_at = "expired", error.result(), now_ms()
            event(db, acct, "command_expired", error.result(), command_id=cmd.id, plan_id=cmd.plan_id)
            return None
        if (preparation and error.code in WAITABLE | {"ANALYSIS_INPUT_PENDING", "SOURCE_NOT_READY"}
                and cmd.payload["action"] == "open"):
            record(db, plan, reason=error.code)
            return None
        cmd.state = "rejected"
        cmd.result = error.result()
        event(db, acct, "command_rejected", error.result(), command_id=cmd.id, plan_id=cmd.plan_id)
        return None
    opening = (rev.spec.get("opening_policy_v3") or rev.spec.get("opening_policy_v2"))
    guard = None
    if opening and preparation and cmd.payload["action"]=="open" and (
            cmd.step_id == rev.spec["steps"][0]["id"] or (rev.spec["steps"][0].get("initial_stop_v1")
            and preparation.value.get("opening_dispatch",{}).get("branch")=="retest"
            and cmd.payload.get("order_type","").endswith("_limit")
            and cmd.payload.get("price")==opening["retest"])):
        state = preparation.value.get("opening", {})
        if opening.get("clock"):
            cmd.expires_at = min(cmd.expires_at, opening["deadline"])
        if not state.get("ordinary"):
            if opening.get("clock"):
                if not state.get("window") or state.get("terminal"):
                    return None
                opening={**opening,"window":state["window"]}
            if now_ms() >= opening["window"]:
                return None
            cmd.expires_at = min(cmd.expires_at, opening["window"])
            guard = dict(epoch=state["epoch"], cursor=state["cursor"], branch=state.get("branch","original"),
                         price=opening["price"], limit=opening["limit"], boundary=opening["boundary"])
    dispatched_at = now_ms()
    if dispatched_at >= cmd.expires_at:
        _expire_queued(db, acct, registered, dispatched_at)
        return None
    if preparation or _once_guard(db, cmd):
        cmd.expires_at = min(cmd.expires_at, dispatched_at + 30_000)
    if (cmd.result or {}).get("waiting_guard"):
        cmd.result = None
    if cmd is not registered:
        try:
            cmd = _publish_candidate(db, acct, plan, rev, registered, cmd)
        except CapabilityError as error:
            registered.state, registered.result, registered.updated_at = "rejected", error.result(), now_ms()
            event(db, acct, "command_rejected", error.result(), command_id=registered.id, plan_id=plan.id)
            return None
    if guard:
        preparation.value = {**preparation.value, "opening_dispatch":guard}
        event(db, acct, "opening_dispatch", {**guard, "quote":state["last"], "payload":cmd.payload,
              "spread":format(Decimal(state["last"][2])-Decimal(state["last"][1]),"f"),
              "peak":state.get("peak"),"window":opening["window"],"until":cmd.payload.get("pending_until"),
              "lots":cmd.payload["lots"],"order_type":cmd.payload["order_type"],"price":cmd.payload["price"],
              "worst_risk":preparation.value.get("opening_budget",{}).get("worst_risk")},
              plan_id=plan.id, command_id=cmd.id)
    if preparation and cmd.payload.get("pending_until") and preparation.value.get("rolling_path"):
        preparation.value = {**preparation.value, "rolling_path": {}}
    if rolling_guard := getattr(cmd, "rolling_guard", None):
        guard = rolling_guard
        event(db, acct, "trend_chase_dispatch", guard, plan_id=plan.id, command_id=cmd.id)
    cmd.state, cmd.generation, cmd.updated_at = "dispatched", generation, dispatched_at
    from .commands import stop_record
    audit = stop_record(getattr(cmd, "stop_calculation", None) or {}, cmd.payload, None)
    event(db, acct, "command_dispatched", {"generation": generation, **audit}, command_id=cmd.id, plan_id=cmd.plan_id)
    return {"type": "command", **({"opening_guard":guard} if guard else {}), "command_id": cmd.id, "request_id": cmd.request_id,
            "intent_hash": digest(cmd.payload), "generation": generation, "identity": acct.identity,
            "expires_at": cmd.expires_at, "max_account_risk_usd": rev.spec["max_account_risk_usd"], "payload": cmd.payload}


def receipt(db, acct, generation, body):
    fence(acct, generation)
    cmd = db.get(m.Command, body.command_id)
    if not cmd or cmd.account_id != acct.id:
        fail("NOT_FOUND", "Unknown bridge command")
    if cmd.state == "accepted" or cmd.generation is None:
        fail("INVALID_RECEIPT", "Command has never been dispatched")
    evidence = body.model_dump(mode="json")
    event(db, acct, "bridge_receipt", evidence, key="receipt:" + digest(evidence),
          command_id=cmd.id, plan_id=cmd.plan_id, occurred_at=body.occurred_at)
    # Late generation receipts and contradictory final results only append evidence.
    not_sent = (body.state=="rejected" and body.evidence.get("not_submitted") is True
                and body.evidence.get("stage") in {"file_precondition_v1", "ea_preflight_v1"}
                and body.evidence.get("generation")==cmd.generation
                and not body.evidence.get("order") and not body.evidence.get("broker_verified"))
    recovered = (cmd.state == "unknown" and body.evidence.get("journal_recovered") is True
                 and (not_sent or body.evidence.get("broker_verified") is True)
                 and body.evidence.get("intent_hash") == digest(cmd.payload))
    if (cmd.generation != generation and not recovered) or cmd.state in TERMINAL:
        return
    if cmd.state == "unknown" and body.state != "unknown":
        # Explicit result query must return durable terminal journal + broker facts.
        if not recovered:
            return
    if body.state=="rejected" and body.evidence.get("reason")=="MT4 error 132":
        symbol=cmd.payload["symbol"]
        acct.snapshot={**acct.snapshot,"broker_halts":{**acct.snapshot.get("broker_halts",{}),
                       symbol:{"at":now_ms(),"command":cmd.id}}}
        event(db,acct,"broker_market_closed",{"symbol":symbol},command_id=cmd.id,plan_id=cmd.plan_id)
    if body.state == "succeeded" and not body.evidence.get("broker_verified"):
        fail("INVALID_RECEIPT", "Success requires broker-verified facts")
    if body.state == "succeeded":
        from .schemas import Order

        fact = Order.model_validate(body.evidence.get("order"))
        if fact.symbol != cmd.payload["symbol"] or body.evidence.get("intent_hash") != digest(cmd.payload):
            fail("INVALID_RECEIPT", "Broker evidence does not match the dispatched intent")
        action = cmd.payload["action"]
        if (action == "cancel" and not cmd.payload.get("expected_identity")
                and body.evidence.get("reason") == "cancellation confirmed by broker history"):
            # A legacy terminal may still replay a history-only match.
            cmd.state = "unknown"
            cmd.updated_at = now_ms()
            cmd.result = {**body.evidence, "confirmation_violations": ["legacy_cancellation_identity_missing"]}
            event(db, acct, "command_unknown", {"reason": "legacy_cancellation_identity_missing"},
                  key=f"command:{cmd.id}:legacy-cancel", command_id=cmd.id, plan_id=cmd.plan_id)
            return
        if action != "open" and cmd.payload.get("expected_identity") and digest([
                fact.ticket, fact.order_type, fact.open_time or fact.broker_time]) != cmd.payload["expected_identity"]:
            cmd.state, cmd.updated_at = "unknown", now_ms()
            cmd.result = {**body.evidence, "confirmation_violations": ["ticket_identity_changed"]}
            event(db, acct, "command_unknown", {"reason": "ticket_identity_changed"},
                  key=f"command:{cmd.id}:identity", command_id=cmd.id, plan_id=cmd.plan_id)
            return
        if action == "cancel" and (fact.ticket != cmd.payload["ticket"] or fact.status != "cancelled"):
            cmd.state, cmd.updated_at = "unknown", now_ms()
            cmd.result = {**body.evidence, "confirmation_violations": ["cancellation_not_confirmed"]}
            event(db, acct, "command_unknown", {"reason": "cancellation_not_confirmed"},
                  key=f"command:{cmd.id}:confirmation", command_id=cmd.id, plan_id=cmd.plan_id)
            return
        if action == "close":
            run = db.scalar(select(m.RuleRun).where(m.RuleRun.command_id == cmd.id))
            expected = run.evidence.get("expected_remainder") if run else None
            rest = body.evidence.get("remaining_order")
            if expected and (not rest or rest.get("status") != "position"
                    or not rest.get("ticket") or rest["ticket"] != body.evidence.get("remaining_ticket")
                    or any(rest.get(k) != expected[k] for k in ("symbol", "order_type"))
                    or any(rest.get(k) is None or Decimal(rest[k]) != Decimal(expected[k])
                           for k in ("lots", "open_price", "sl", "tp"))):
                cmd.state, cmd.updated_at = "unknown", now_ms()
                cmd.result = {**body.evidence, "confirmation_violations": ["remainder_protection_mismatch"]}
                event(db, acct, "command_unknown", {"reason": "remainder_protection_mismatch"},
                      key=f"command:{cmd.id}:confirmation", command_id=cmd.id, plan_id=cmd.plan_id)
                return
        if action == "modify":
            run = db.scalar(select(m.RuleRun).where(m.RuleRun.command_id == cmd.id))
            expected = run.evidence.get("expected_modification") if run else None
            if expected and ((cmd.payload.get("gtc") and not fact.gtc) or fact.ticket != expected["ticket"] or fact.status != expected["status"]
                    or (cmd.payload.get("expected_expiration") and fact.expiration != cmd.payload["expected_expiration"])
                    or any(Decimal(getattr(fact, key)) != Decimal(expected[key])
                           for key in ("lots", "open_price", "sl", "tp"))):
                cmd.state, cmd.updated_at = "unknown", now_ms()
                cmd.result = {**body.evidence, "confirmation_violations": ["protection_modification_mismatch"]}
                event(db, acct, "command_unknown", {"reason": "protection_modification_mismatch"},
                      key=f"command:{cmd.id}:confirmation", command_id=cmd.id, plan_id=cmd.plan_id)
                return
        if cmd.payload["action"] == "open":
            D = Decimal
            violations = []
            if fact.status not in {"pending", "position"}:
                violations.append("opening_order_not_active")
            if cmd.payload.get("gtc") and fact.status == "pending" and not fact.gtc:
                violations.append("pending_gtc_unverified")
            if cmd.payload.get("pending_until") and fact.status == "pending":
                expected_expiration = (int(cmd.payload["pending_until"]) // 1000) * 1000
                expiry_delta = (expected_expiration - fact.expiration) if fact.expiration is not None else None
                # Some MT4 servers store pending expiry at minute precision.
                # Earlier expiry is safe only within that known quantization window.
                if (expiry_delta is None or not 0 <= expiry_delta < 60_000) and not minute_early(
                        acct.identity, expected_expiration, fact.expiration):
                    violations.append("pending_expiration_mismatch")
            from .reconciliation import pending_fill_matches
            scale_batch = False
            if cmd.payload.get("pending_until") and fact.status=="position":
                scale_run = db.scalar(select(m.RuleRun).where(m.RuleRun.command_id==cmd.id))
                scale_batch = bool(scale_run and (scale_run.evidence.get("scale") or {}).get("batch"))
            immediate_fill = bool((cmd.payload.get("gtc") or cmd.payload.get("pending_until")) and fact.status=="position"
                and fact.order_type==cmd.payload["order_type"].split("_")[0]
                and pending_fill_matches(fact.model_dump(),cmd.id)
                and (origin := db.get(m.Revision,(cmd.plan_id,cmd.version)))
                and (scale_batch or cmd.payload.get("gtc") or origin.spec.get("opening_policy_v3") or origin.spec.get("opening_policy_v2") or origin.spec["steps"][0].get("initial_stop_v1")
                     or ((origin.spec["steps"][0].get("condition") or {}).get("signal") or {}).get("trend_pending_v1")))
            if (fact.order_type != cmd.payload["order_type"] and not immediate_fill) or D(fact.lots) != D(cmd.payload["lots"]):
                violations.append("opening_quantity_or_direction_changed")
            if D(fact.sl) <= 0:
                violations.append("initial_protection_missing")
            elif D(fact.sl) != D(cmd.payload["sl"]):
                violations.append("initial_sl_changed")
            if D(fact.tp) != D(cmd.payload.get("tp", "0")):
                violations.append("initial_tp_changed")
            market = cmd.payload["order_type"] in {"buy", "sell"}
            if fact.status == "position" and cmd.plan_id:
                revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
                from .order_target import logical_entry
                if revision and (revision.spec.get("opening_policy_v3") or revision.spec.get("opening_policy_v2")) and logical_entry(db,revision,cmd):
                    from .opening_execution import fill_violation
                    violation = fill_violation((revision.spec.get("opening_policy_v3") or revision.spec.get("opening_policy_v2")), cmd.payload, fact.open_price)
                    if violation:
                        violations.append(violation)
            if not immediate_fill and abs(D(fact.open_price) - D(cmd.payload["price"])) > (D(cmd.payload["max_deviation"]) if market else D(0)):
                violations.append("opening_price_outside_approved_limit")
            rule = next((r for r in acct.snapshot.get("instruments", []) if r["symbol"] == fact.symbol), None)
            if not rule:
                violations.append("filled_risk_unknown")
            if rule and D(fact.sl) > 0:
                from ..capabilities.context import CapabilityError
                from .money import usd_tick_value
                try:
                    rate = usd_tick_value(acct, rule, now_ms())
                except CapabilityError:
                    rate = None
                    violations.append("filled_currency_conversion_unknown")
                if rate is not None:
                    risk = max(D(0), (D(fact.open_price) - D(fact.sl)) * (1 if fact.order_type.startswith("buy") else -1))
                    risk = risk / D(rule["tick_size"]) * D(fact.lots) * rate
                    revision = db.get(m.Revision,(cmd.plan_id,cmd.version))
                    from .order_target import entry_cost
                    if costs:=entry_cost(db,acct,revision,cmd):
                        from .opening_policy import fee_usd
                        risk+=fee_usd(acct,costs,fact.lots,now_ms(),fact.commission)
                    if risk > D(cmd.payload["max_loss_usd"]):
                        violations.append("filled_risk_outside_approved_limit")
                    total = risk
                    for other in acct.snapshot.get("orders", []):
                        if other["ticket"] == fact.ticket:
                            continue
                        contract = next((r for r in acct.snapshot.get("instruments", []) if r["symbol"] == other["symbol"]), None)
                        contract = contract or other.get("valuation")
                        if not contract or D(contract["tick_size"]) <= 0 or D(contract["tick_value"]) <= 0 or D(other["sl"]) <= 0:
                            violations.append("filled_account_risk_unknown")
                            break
                        try:
                            from .money import reserved_fee
                            other_tick = usd_tick_value(acct, contract, now_ms())
                            total += reserved_fee(acct,other,now_ms())
                        except CapabilityError:
                            violations.append("filled_account_risk_unknown")
                            break
                        total += (max(D(0), (D(other["open_price"]) - D(other["sl"])) * (1 if other["order_type"].startswith("buy") else -1)) /
                                  D(contract["tick_size"]) * other_tick * D(other["lots"]))
                    revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
                    from .group_risk import verify_fill
                    try:
                        verify_fill(db,acct,cmd,revision.spec,fact.ticket,risk)
                    except CapabilityError as exc:
                        violations.append("filled_group_risk_outside_approved_limit" if exc.code=="GROUP_RISK_LIMIT"
                                          else "filled_group_risk_unknown")
                    if total > D(revision.spec["max_account_risk_usd"]):
                        violations.append("filled_account_risk_outside_approved_limit")
            if violations:
                cmd.state, cmd.updated_at = "unknown", now_ms()
                cmd.result = {**body.evidence, "protection_violations": violations}
                event(db, acct, "command_unknown", {"reason": "broker_result_outside_approved_protection",
                      "violations": violations}, key=f"command:{cmd.id}:protection", command_id=cmd.id, plan_id=cmd.plan_id)
                return
    changed = cmd.state != body.state
    cmd.state, cmd.result, cmd.updated_at = body.state, body.evidence, now_ms()
    if changed and body.state == "succeeded" and acct.snapshot:
        from .positions import confirmed
        from .reconciliation import record_snapshot

        db.flush()
        confirmed(db, cmd)
        from .manual import record as manual_record
        manual_record(db,acct,cmd)
        record_snapshot(db, acct, acct.snapshot, check_protection=False)
        observed_order = body.evidence.get("remaining_order") or body.evidence["order"]
        direct = (action=="open" and db.get(m.Plan,cmd.plan_id).state=="direct"
                  and db.get(m.ConditionState,(cmd.plan_id,cmd.version,"entry")))
        acct.snapshot = {**acct.snapshot, "reconcile_next_snapshot": {"at": cmd.updated_at, "order": observed_order,
                         **({"direct_part":cmd.id} if direct else {}),
                         **({"protection_modify": True, "command_id": cmd.id} if action == "modify" and expected else {})}}
    if changed and body.state != "executing":
        event(db, acct, "command_" + body.state, {"state": body.state, "result": body.evidence},
              key=f"command:{cmd.id}:{body.state}", command_id=cmd.id, plan_id=cmd.plan_id,
              occurred_at=body.occurred_at)


def expire_commands(db, acct):
    for cmd in db.scalars(select(m.Command).where(m.Command.account_id == acct.id,
                               m.Command.state.in_(ACTIVE - {"unknown"}), m.Command.expires_at <= now_ms())):
        if cmd.state == "accepted":
            _expire_queued(db, acct, cmd, now_ms())
        else:
            cmd.state, cmd.updated_at = "unknown", now_ms()
        event(db, acct, "command_" + cmd.state, {"reason": "deadline"}, command_id=cmd.id, plan_id=cmd.plan_id)
