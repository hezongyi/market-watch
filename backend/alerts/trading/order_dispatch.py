"""Account-locked candidate selection, approval and risk revalidation. No transport IO."""

from decimal import Decimal

from sqlalchemy import select

from . import models as m
from .broker_contract import command_frame, fence
from .commands import check_risk, expire_queued, once_guard
from .domain import FRESH_MS, blockers, digest, fail
from .events import event


def recheck_entry(db, acct, cmd, rev, clock):
    from .inputs import candle_capture_sample
    from .schemas import PlanSpec

    spec = PlanSpec.model_validate(rev.spec)
    from .entry_preparation import check_stop_account

    check_stop_account(acct, spec, admission=False)
    if (
        spec.steps
        and spec.steps[0].condition.signal
        and spec.steps[0].condition.signal.trend_pending_v1
        and not cmd.step_id.startswith("si_")
        and cmd.payload["action"] == "modify"
        and cmd.payload.get("price")
    ):
        from .candle_pending import recheck_modify

        recheck_modify(db, acct, cmd, spec, clock())
        return
    if spec.schema_version == 2:
        from .scale_engine import dispatch as dispatch_scale

        if dispatch_scale(db, acct, cmd, spec):
            return
        from .group_risk import check_dispatch

        if (
            not spec.steps
            or not spec.steps[0].initial_stop_v1
            or cmd.step_id in {s.id for s in spec.steps if s.module == "add"}
        ):
            check_dispatch(db, acct, db.get(m.Plan, cmd.plan_id), cmd, spec)
        if any(s.module == "add" and s.id == cmd.step_id for s in spec.steps):
            return
    at = clock()
    if (
        spec.steps
        and spec.steps[0].condition.signal
        and spec.steps[0].condition.signal.trend_pending_v1
        and cmd.payload["action"] == "open"
    ):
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
        adjust_dispatch(db, acct, plan, spec, prepared(db, plan), cmd, at)
    if spec.steps and spec.steps[0].initial_stop_v1:
        from .candle_stop import recheck

        recheck(db, acct, db.get(m.Plan, cmd.plan_id), spec, cmd, at)
        check_dispatch(db, acct, db.get(m.Plan, cmd.plan_id), cmd, spec)
    if (
        spec.schema_version == 2
        and not spec.split_entry
        and spec.steps
        and spec.steps[0].module == "entry"
        and not spec.steps[0].condition.capture
        and cmd.step_id == spec.steps[0].id
        and cmd.payload.get("order_type") in {"buy_limit", "buy_stop", "sell_limit", "sell_stop"}
    ):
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
            if step.intent.order_type in {"buy", "sell"} and (
                not frozen or not frozen["observed_at"] <= at < frozen["execution_deadline"]
            ):
                fail("ENTRY_WINDOW_MISSED", "无有效收盘信号")
            from .entry_quality import require_grant

            require_grant(db, acct, step, at, cmd.plan_id)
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
            budget = Decimal(step.condition.capture.max_chase_atr) * Decimal(
                frozen["source"]["atr14"]
            )
            execution = Decimal(quote["ask" if side == "buy" else "bid"])
            if abs(execution - Decimal(frozen["entry"])) > budget:
                fail("DEVIATION_LIMIT", "首次突破已超出批准追入范围")
            if abs(Decimal(sample["quote"]) - Decimal(quote["bid"])) > Decimal(
                step.intent.max_deviation
            ):
                fail("ANALYSIS_INPUT_PENDING", "等待行情源与券商报价回到批准偏差内")
            if abs(execution - Decimal(cmd.payload["price"])) > Decimal(
                cmd.payload["max_deviation"]
            ):
                fail("CAPTURE_REQUOTE", "仍在批准追入范围内，需要更新确定未发出的执行报价")
            return
        if preparation and evidence.get("status") == "needs_review":
            fail("CAPTURE_EVIDENCE_GAP", "缺少足够的连续行情来确认首次触发")
        from .capture_management import _reached

        if preparation and _reached(step, Decimal(sample["quote"]), cmd.payload["price"]):
            fail("ANALYSIS_INPUT_PENDING", "等待值守线程核对首次突破")
        if step.initial_stop_v1 or step.capture_fixed_sl:
            from .candle_stop import for_step

            sample["initial_sl"] = for_step(db, acct, step, at)["sl"]
        if any(
            prior.get(k) != sample.get(k)
            for k in (
                "reference_start",
                "reference_end",
                "entry",
                "initial_sl",
                "atr14",
                "revision_id",
            )
        ):
            fail("SOURCE_BINDING_CHANGED", "Capture reference changed before dispatch")


def _checked_command(db, acct, plan, rev, registered, clock):
    """Only the detached candidate may change. Retire and replace atomically."""
    from .order_target import logical_entry

    first = (rev.spec.get("steps") or [{}])[0]
    if not (
        first.get("initial_stop_v1")
        and registered.payload["action"] == "open"
        and logical_entry(db, rev, registered)
    ):
        recheck_entry(db, acct, registered, rev, clock)
        return registered
    if ((first.get("condition") or {}).get("signal") or {}).get("trend_pending_v1"):
        recheck_entry(db, acct, registered, rev, clock)
        return registered
    if registered.generation is not None or registered.state != "accepted":
        fail("RECONCILIATION_REQUIRED", "原指令可能已派发，请先核对")
    candidate = m.Command(
        **{c.name: getattr(registered, c.name) for c in m.Command.__table__.columns}
    )
    candidate.payload = registered.payload.copy()
    recheck_entry(db, acct, candidate, rev, clock)
    if candidate.payload == registered.payload:
        registered.stop_calculation = getattr(candidate, "stop_calculation", None)
        return registered
    return candidate


def _publish_candidate(db, acct, plan, rev, registered, candidate, clock):
    from .commands import register
    from .pending_entry import _state
    from .schemas import PlanSpec

    spec = PlanSpec.model_validate(rev.spec)
    step = spec.steps[0]
    at = clock()
    if at >= candidate.expires_at:
        fail("PLAN_EXPIRED", "重算期间已超过派发时限")
    with db.begin_nested():
        registered.state = "expired"
        registered.updated_at = at
        registered.result = {"reason": "SUPERSEDED_BEFORE_DISPATCH"}
        suffix = digest([registered.id, candidate.payload])[:24]
        new = register(
            db,
            acct,
            plan,
            spec,
            step,
            candidate.payload,
            at=at,
            request_id="reprice:" + registered.id,
            command_step="reprice_" + suffix,
            intent_hash=digest(candidate.payload),
            deadline=candidate.expires_at,
            evidence={"supersedes": registered.id, **getattr(candidate, "stop_calculation", {})},
            wait_before_send=True,
        )
        _state(db, plan, step, {"entry_command_id": new.id})
        event(
            db,
            acct,
            "initial_stop_superseded",
            {"previous": registered.id, "sl": new.payload["sl"], "lots": new.payload["lots"]},
            command_id=new.id,
            plan_id=plan.id,
        )
    return new


def dispatch(db, acct, generation, clock):
    fence(acct, generation)
    # A reconnect starts a new sequence. Do not evaluate queued orders using
    # the previous executor's capabilities before this generation reports in.
    if acct.sequence == 0:
        return None
    if db.scalar(
        select(m.Command.id).where(
            m.Command.account_id == acct.id,
            m.Command.state.in_({"unknown", "dispatched", "executing"}),
        )
    ):
        return None
    from .coordination import GUARD_WAITS, next_command

    cmd = next_command(db, acct)
    if not cmd:
        return None
    if cmd.expires_at <= clock():
        expire_queued(db, acct, cmd, clock())
        return None
    plan = db.get(m.Plan, cmd.plan_id)
    from .entry_preparation import WAITABLE, prepared
    from .supervision import adds_risk, record, require_runtime

    preparation = prepared(db, plan)
    if plan.state in {"stopped", "transferred", "released", "completed", "archived"} or (
        plan.state == "paused_entries" and adds_risk(cmd.payload)
    ):
        cmd.state = "rejected"
        cmd.result = {"reason": "plan_stopped_before_dispatch"}
        return None
    if preparation and blockers(acct, clock()):
        if cmd.payload["action"] == "open":
            record(db, plan, reason="EXECUTION_NOT_READY")
        return None
    rev = db.get(m.Revision, (cmd.plan_id, cmd.version))
    from ..capabilities.context import CapabilityError

    registered = cmd
    try:
        if plan.approved_version != cmd.version:
            fail("NOT_APPROVED", "Approved version changed")
        if plan.state == "direct":
            from .direct_parts import check

            check(db, acct, cmd, plan)
        if cmd.payload.get("ticket") and not cmd.payload.get("expected_identity"):
            from .commands import upgrade_target

            cmd.payload = upgrade_target(db, acct, plan, cmd.payload)
        if rev.spec.get("schema_version") == 2:
            from .revisions import verify_run

            verify_run(db, acct, cmd)
            if proof := once_guard(db, cmd):
                from .protection import revalidate_guard

                if not revalidate_guard(db, acct, cmd, proof, clock()):
                    return None
        elif cmd.payload.get("ticket"):
            from .manual import check_approval
            from .schemas import PlanSpec

            step = next(
                (s for s in PlanSpec.model_validate(rev.spec).steps if s.id == cmd.step_id), None
            )
            if step and step.intent.ticket:
                check_approval(db, acct, plan, step)
            else:
                from .positions import require_unclaimed

                require_unclaimed(db, acct, cmd.payload["ticket"], plan.id)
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
            if (
                rev.spec.get("entry_policy")
                and cmd.payload["action"] == "open"
                and cmd.payload["order_type"] in {"buy", "sell"}
            ):
                fail("TOUCH_ONLY", "禁止计划市价入场")
            if not cmd.payload.get("gtc"):
                cmd = _checked_command(db, acct, plan, rev, cmd, clock)
        check_risk(db, acct, plan, cmd.payload, clock(), rev.spec["max_account_risk_usd"])
        if adds_risk(cmd.payload):
            from .entry_quality import dispatch_limit

            cmd.expires_at = dispatch_limit(db, acct, cmd, rev, clock())
    except CapabilityError as error:
        cmd = registered
        if error.code in GUARD_WAITS and (proof := once_guard(db, cmd)):
            # Keep the single unsent reservation. Only a local precondition
            # may wait; a sent, unknown or broker-rejected command never retries.
            if (cmd.result or {}).get("waiting_guard") != error.code:
                cmd.result = {"waiting_guard": error.code}
                event(
                    db,
                    acct,
                    "protection_waiting",
                    {
                        "reason": error.code,
                        "step_id": proof["parent_step"],
                        "ticket": cmd.payload["ticket"],
                    },
                    command_id=cmd.id,
                    plan_id=cmd.plan_id,
                    key=f"guard-wait:{cmd.id}:{error.code}",
                )
            return None
        if preparation and rev.spec.get("entry_policy") and error.code == "TREND_INVALIDATED":
            # Other GTC tickets may already be live. The batch owns terminal settlement.
            cmd.state, cmd.result, cmd.updated_at = "expired", error.result(), clock()
            event(
                db, acct, "command_expired", error.result(), command_id=cmd.id, plan_id=cmd.plan_id
            )
            return None
        if (
            preparation
            and error.code in {"TREND_INVALIDATED", "TREND_MISSED"}
            and cmd.payload["action"] == "modify"
        ):
            preparation.value = {**preparation.value, "rolling_terminal": error.code}
            cmd.state, cmd.result, cmd.updated_at = "expired", error.result(), clock()
            return None
        if (
            preparation
            and error.code in {"TREND_INVALIDATED", "TREND_MISSED", "TREND_WINDOW_SHORT"}
            and cmd.payload["action"] == "open"
            and cmd.generation is None
        ):
            from .schemas import PlanSpec
            from .trend_pending import consume

            cmd.state, cmd.result, cmd.updated_at = "expired", error.result(), clock()
            consume(db, acct, plan, PlanSpec.model_validate(rev.spec).steps[0], error.code)
            return None
        if (
            preparation
            and error.code in {"ENTRY_LEVEL_PASSED", "TREND_COVERAGE_UNKNOWN"}
            and cmd.generation is None
            and cmd.payload["action"] == "open"
            and ((rev.spec["steps"][0].get("condition") or {}).get("signal") or {}).get(
                "trend_pending_v1"
            )
        ):
            cmd.state, cmd.result, cmd.updated_at = "expired", {"code": "CAPTURE_REQUOTE"}, clock()
            event(
                db, acct, "command_expired", error.result(), command_id=cmd.id, plan_id=cmd.plan_id
            )
            return None
        if preparation and error.code == "OPENING_ENDED":
            from .opening_execution import finish
            from .schemas import PlanSpec

            cmd.state, cmd.result, cmd.updated_at = "expired", error.result(), clock()
            finish(db, plan, acct, PlanSpec.model_validate(rev.spec), preparation.value["opening"])
            return None
        if preparation and error.code in {"CAPTURE_TRIGGERED", "CAPTURE_REQUOTE"}:
            cmd.state, cmd.result, cmd.updated_at = "expired", error.result(), clock()
            event(
                db, acct, "command_expired", error.result(), command_id=cmd.id, plan_id=cmd.plan_id
            )
            return None
        if (
            preparation
            and error.code in WAITABLE | {"ANALYSIS_INPUT_PENDING", "SOURCE_NOT_READY"}
            and cmd.payload["action"] == "open"
        ):
            record(db, plan, reason=error.code)
            return None
        cmd.state = "rejected"
        cmd.result = error.result()
        event(db, acct, "command_rejected", error.result(), command_id=cmd.id, plan_id=cmd.plan_id)
        return None
    opening = rev.spec.get("opening_policy_v3") or rev.spec.get("opening_policy_v2")
    guard = None
    if (
        opening
        and preparation
        and cmd.payload["action"] == "open"
        and (
            cmd.step_id == rev.spec["steps"][0]["id"]
            or (
                rev.spec["steps"][0].get("initial_stop_v1")
                and preparation.value.get("opening_dispatch", {}).get("branch") == "retest"
                and cmd.payload.get("order_type", "").endswith("_limit")
                and cmd.payload.get("price") == opening["retest"]
            )
        )
    ):
        state = preparation.value.get("opening", {})
        if opening.get("clock"):
            cmd.expires_at = min(cmd.expires_at, opening["deadline"])
        if not state.get("ordinary"):
            if opening.get("clock"):
                if not state.get("window") or state.get("terminal"):
                    return None
                opening = {**opening, "window": state["window"]}
            if clock() >= opening["window"]:
                return None
            cmd.expires_at = min(cmd.expires_at, opening["window"])
            guard = dict(
                epoch=state["epoch"],
                cursor=state["cursor"],
                branch=state.get("branch", "original"),
                price=opening["price"],
                limit=opening["limit"],
                boundary=opening["boundary"],
            )
    dispatched_at = clock()
    if dispatched_at >= cmd.expires_at:
        expire_queued(db, acct, registered, dispatched_at)
        return None
    if preparation or once_guard(db, cmd):
        cmd.expires_at = min(cmd.expires_at, dispatched_at + 30_000)
    if (cmd.result or {}).get("waiting_guard"):
        cmd.result = None
    if cmd is not registered:
        try:
            cmd = _publish_candidate(db, acct, plan, rev, registered, cmd, clock)
        except CapabilityError as error:
            registered.state, registered.result, registered.updated_at = (
                "rejected",
                error.result(),
                clock(),
            )
            event(
                db,
                acct,
                "command_rejected",
                error.result(),
                command_id=registered.id,
                plan_id=plan.id,
            )
            return None
    if guard:
        preparation.value = {**preparation.value, "opening_dispatch": guard}
        event(
            db,
            acct,
            "opening_dispatch",
            {
                **guard,
                "quote": state["last"],
                "payload": cmd.payload,
                "spread": format(Decimal(state["last"][2]) - Decimal(state["last"][1]), "f"),
                "peak": state.get("peak"),
                "window": opening["window"],
                "until": cmd.payload.get("pending_until"),
                "lots": cmd.payload["lots"],
                "order_type": cmd.payload["order_type"],
                "price": cmd.payload["price"],
                "worst_risk": preparation.value.get("opening_budget", {}).get("worst_risk"),
            },
            plan_id=plan.id,
            command_id=cmd.id,
        )
    if preparation and cmd.payload.get("pending_until") and preparation.value.get("rolling_path"):
        preparation.value = {**preparation.value, "rolling_path": {}}
    if rolling_guard := getattr(cmd, "rolling_guard", None):
        guard = rolling_guard
        event(db, acct, "trend_chase_dispatch", guard, plan_id=plan.id, command_id=cmd.id)
    cmd.state, cmd.generation, cmd.updated_at = "dispatched", generation, dispatched_at
    from .commands import stop_record

    audit = stop_record(getattr(cmd, "stop_calculation", None) or {}, cmd.payload, None)
    event(
        db,
        acct,
        "command_dispatched",
        {"generation": generation, **audit},
        command_id=cmd.id,
        plan_id=cmd.plan_id,
    )
    return command_frame(acct, cmd, generation, rev.spec["max_account_risk_usd"], guard)
