"""Serial, account-locked maintenance of a single GTC entry opportunity."""

from copy import deepcopy
from decimal import Decimal as D

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from .candle_pending import cursor, verify_gap
from .capture_management import _action_for_ticket
from .commands import blocking, register
from .domain import digest, fail, order_hash
from .entry_signal import check_pending_side
from .order_target import budget_entry, contract, rolling_entry
from .supervision import record
from .touch import allocate, enabled, facts, require_gtc, state


def target(db, acct, plan, spec, step, at, tickets):
    from .ticket_terms import capacity

    payload, proof = _target(db, acct, plan, spec, step, at, tickets)
    count = len(allocate(payload["lots"], spec.entry_policy.parts, contract(acct, step.intent)))
    capacity(db, acct, count, plan=plan, replace=tickets)
    return payload, proof


def _target(db, acct, plan, spec, step, at, tickets):
    from .candle_capture import capture_period
    from .entry_session import require_pending

    if not enabled(acct):
        fail("TOUCH_UNAVAILABLE", "新版入场已关闭，保留持仓管理")
    if plan.approved_version != plan.version:
        from types import SimpleNamespace

        from .entry_preparation import prepared
        from .schemas import PlanSpec

        prep = prepared(db, plan)
        approved = db.get(m.Revision, (plan.id, plan.approved_version))
        if not prep or not prep.value.get("watch_v1") or not approved:
            fail("REVIEW_CHANGED", "请先核对未批准修订")
        signed = PlanSpec.model_validate(approved.spec)
        if not signed.touch or signed != spec or step != signed.steps[0]:
            fail("REVIEW_CHANGED", "仅允许当前批准版本继续值守")
        plan = SimpleNamespace(id=plan.id, account_id=plan.account_id, state=plan.state,
                               version=plan.approved_version, approved_version=plan.approved_version)
    from .touch import reserved

    remaining = D(spec.max_account_risk_usd) - reserved(db, acct, plan.id)
    spec = spec.model_copy(update={"max_account_risk_usd": str(remaining)})
    if rolling_entry(step):
        from .trend_pending import target as rolling_target

        return rolling_target(db, acct, plan, spec, step, at, tickets or None)
    require_pending(db, acct, step, at, gtc=True)
    intent = step.intent
    payload = intent.model_dump(exclude_none=True, exclude_unset=True)
    payload.update(action="open", gtc=True, entry_policy="fixed_v1")
    evidence = dict(execution_deadline=at + 30_000)
    if step.condition.signal:
        from .entry_quality import require_grant
        from .entry_signal import verify_source

        require_grant(db, acct, step, at, plan.id)
        evidence["comparison"] = verify_source(db, acct, step, at)
    if step.condition.capture:
        from .entry_signal import capture_sample
        from .inputs import candle_capture_sample

        sample = capture_sample(
            step, contract(acct, intent), candle_capture_sample(db, step.condition.capture, at=at)
        )
        if sample["reference_end"] != sample["current_bar_start"] or abs(
            D(sample["quote"]) - D(acct.snapshot["quotes"][intent.symbol]["bid"])
        ) > D(intent.max_deviation):
            fail("SOURCE_NOT_READY", "等待回撤参考柱和券商报价一致")
        payload.update(price=sample["entry"], sl=step.capture_fixed_sl or sample["initial_sl"])
        evidence["source"] = sample
        binding = step.condition.capture
        start, end = capture_period(at, binding.timeframe, binding.calendar)
        if sample["current_bar_start"] != start or sample["observed_at"] < start:
            fail("ANALYSIS_INPUT_PENDING", "当前柱尚无有效报价")
        evidence["execution_deadline"] = min(evidence["execution_deadline"], end)
    if step.initial_stop_v1:
        from .candle_stop import for_step, resolve_entry

        stop = (
            for_step(db, acct, step, at)
            if step.condition.capture
            else resolve_entry(db, acct, plan, step, at)
        )
        payload["sl"] = stop["sl"]
        evidence["initial_stop"] = stop
        _, end = capture_period(at, step.initial_stop_v1.timeframe, step.stop_source.calendar)
        evidence["execution_deadline"] = min(evidence["execution_deadline"], end)
    check_pending_side(payload, acct.snapshot["quotes"].get(intent.symbol), at)
    budget = budget_entry(acct, spec, step, payload, at, replacing=tickets)
    payload["lots"] = budget["lots"]
    evidence["budget"] = budget
    return payload, evidence


def _cap(spec, total):
    if spec.group_budget_usd:
        total["max_loss_usd"] = str(min(D(spec.group_budget_usd), D(total["max_loss_usd"])))
    return total


def _bound(part, payload):
    # Aggregate approval is shared across legs, including during a partial roll.
    from decimal import ROUND_DOWN

    if part.get("limit_usd"):
        return part["limit_usd"]
    limit = D(payload["max_loss_usd"]) * D(part["lots"]) / D(payload["lots"])
    return format(limit.quantize(D("0.0000000001"), rounding=ROUND_DOWN), "f")


def _part_payload(total, part):
    return {**total, "lots": part["lots"], "max_loss_usd": _bound(part, total)}


def _enqueue(db, acct, plan, spec, step, at, data, index, payload, evidence):
    from .pending_entry import _state

    part = data["parts"][index]
    seq = data.get("seq", 0) + 1
    suffix = digest([plan.id, plan.approved_version, step.id, seq])[:30]
    alias = "tp_" + digest([plan.id, plan.approved_version, step.id, index])[:30]
    proof = dict(parent=step.id, index=index, alias=alias, seq=seq)
    cmd = register(
        db,
        acct,
        plan,
        spec,
        step,
        payload,
        at=at,
        request_id="touch:" + suffix,
        command_step=step.id if seq == 1 else "tc_" + suffix,
        intent_hash=digest(payload),
        deadline=evidence["execution_deadline"],
        evidence={"trigger_evidence": evidence, "touch_part": proof},
    )
    data.update(seq=seq, latest=cmd.id)
    if payload["action"] == "open":
        for key in ("modify", "prior_modify", "cancel"):
            part.pop(key, None)
        part.update(cmd=cmd.id, replace=False)
    elif payload["action"] == "modify":
        if part.get("modify") and db.get(m.Command, part["modify"]).state == "succeeded":
            part["prior_modify"] = part["modify"]
        part["modify"] = cmd.id
    elif payload["action"] == "cancel":
        part["cancel"] = cmd.id
    _state(db, plan, step, dict(touch=data))
    return "sent"


def _pending(rows):
    return {o["ticket"] for status, o, _ in rows if status == "pending"}


def _filled(rows):
    return any(
        status in {"position", "closed"} or order.get("filled_lots") for status, order, _ in rows
    )


def verify(db, acct, cmd, run):
    """Re-evaluate the allocation before an irreversible broker call."""
    from .schemas import PlanSpec

    proof = run.evidence["touch_part"]
    plan = db.get(m.Plan, cmd.plan_id)
    spec = PlanSpec.model_validate(db.get(m.Revision, (plan.id, cmd.version)).spec)
    step = spec.steps[0]
    data = state(db, plan, step.id)
    if (
        not spec.touch
        or not data
        or data["latest"] != cmd.id
        or data["seq"] != proof["seq"]
        or run.version != cmd.version
        or run.plan_id != plan.id
        or run.rule_id != step.rule_id
        or proof["parent"] != step.id
        or run.target_id != plan.id
        or cmd.intent_hash
        != digest({k: v for k, v in cmd.payload.items() if k != "expected_identity"})
    ):
        fail("MANAGEMENT_CONFLICT", "挂单授权已变化")
    rows = facts(db, acct, plan, data)
    index = proof["index"]
    status, order, _ = rows[index]
    action = cmd.payload["action"]
    if action != "open" and (status != "pending" or order.get("ticket") != cmd.payload["ticket"]):
        fail("TICKET_CONFLICT", "挂单已成交或状态已变化")
    gate = db.get(m.PlanControl, plan.id)
    cancelled = bool(gate and gate.facts.get("cancel_entry") == cmd.version)
    if action == "cancel":
        part = data["parts"][index]
        if part.get("cancel") != cmd.id or order_hash(order) != cmd.payload["expected_order_hash"]:
            fail("TICKET_CONFLICT", "撤单依据已变化")
        if cancelled or not (part.get("replace") or part.get("cleanup")):
            return
    if cancelled:
        fail("ENTRIES_PAUSED", "已取消本次入场")
    if (
        plan.state != "active"
        or data.get("triggered")
        or _filled(rows)
        or any(s == "unknown" for s, _, _ in rows)
    ):
        fail("CAPTURE_REQUOTE", "该次入场已触发或状态待确认")
    if action == "cancel":
        if data["parts"][index].get("replace"):
            if not enabled(acct):
                fail("TOUCH_UNAVAILABLE", "已关闭撤换")
            current, _ = target(db, acct, plan, spec, step, now_ms(), _pending(rows))
            amounts = allocate(
                current["lots"], spec.entry_policy.parts, contract(acct, step.intent)
            )
            if (
                amounts == [p["lots"] for p in data["parts"]]
                and all(
                    D(o[key]) == D(current.get(key) or 0)
                    for s, o, _ in rows
                    if s == "pending"
                    for key in ("sl", "tp")
                )
                and all(s == "pending" for s, _, _ in rows)
            ):
                fail("CAPTURE_REQUOTE", "撤换依据已变化，保留原票")
        return
    at = now_ms()
    require_gtc(acct)
    total, proof = target(db, acct, plan, spec, step, at, _pending(rows))
    part = data["parts"][index]
    if (
        _cap(spec, total) != data["target"]
        or not at < cmd.expires_at <= proof["execution_deadline"]
    ):
        fail("CAPTURE_REQUOTE", "目标或风险额度变化")
    from .ticket_terms import verify_limits

    verify_limits(data["parts"], total, proof["budget"])
    if action == "open":
        if cmd.id != part.get("cmd") or _part_payload(total, part) != cmd.payload:
            fail("MANAGEMENT_CONFLICT", "分票状态不一致")
        if data.get("cursor"):
            verify_gap(acct, total, data["cursor"], at)
    elif action == "modify":
        if (
            cmd.payload["price"] != total["price"]
            or order_hash(order) != cmd.payload["expected_order_hash"]
        ):
            fail("TICKET_CONFLICT", "挂单改价依据已变化")
        check_pending_side(
            dict(total, price=order["open_price"]), acct.snapshot["quotes"][total["symbol"]], at
        )
    else:
        fail("MANAGEMENT_CONFLICT", "未知分票动作")


def _breach(acct, spec, step, rows, at):
    """Use the actual broker inventory, never a prospective replacement or a reservation."""
    from .domain import blockers
    from .group_risk import exposure

    if blockers(acct, at) or acct.snapshot.get("reconcile_next_snapshot"):
        return
    tickets = {
        o["ticket"]
        for status, o, _ in rows
        if status in ("position", "pending") or D(o.get("position_lots") or 0) > 0
    }
    total, entry = exposure(acct, tickets, at)
    for kind, risk, limit in (
        ("ACCOUNT_RISK_LIMIT", total, spec.max_account_risk_usd),
        ("RISK_LIMIT", entry, step.intent.max_loss_usd),
        ("GROUP_RISK_LIMIT", entry, spec.group_budget_usd),
    ):
        if limit and risk > D(limit):
            return dict(
                reason=kind,
                actual_usd=str(risk),
                limit_usd=str(limit),
                at=at,
                tickets=sorted(tickets),
                captured_at=acct.snapshot["captured_at"],
            )


def _cancel(db, acct, plan, spec, step, data, at, rows, *, replace=False, cleanup=False, attempt=0):
    refused = False
    for index, (status, order, _) in enumerate(rows):
        if status != "pending":
            continue
        part = data["parts"][index]
        previous = db.get(m.Command, part["cancel"]) if part.get("cancel") else None
        if previous and previous.state == "rejected" and part.get("attempt", 0) == attempt:
            refused = True
            continue
        if replace and "cursor" not in data:
            point = cursor(acct, step.intent.symbol)
            if not point:
                fail("CAPTURE_EVIDENCE_GAP", "缺少撤换间隙报价")
            data["cursor"] = point
        data["parts"][index].update(
            replace=replace,
            cleanup=cleanup,
            attempt=attempt,
        )
        payload = _action_for_ticket(acct, step, order["ticket"], "cancel")
        return _enqueue(
            db,
            acct,
            plan,
            spec,
            step,
            at,
            data,
            index,
            payload,
            dict(execution_deadline=at + 30_000),
        )

    if refused:
        fail("CANCEL_FAILED", "券商拒绝撤单，请核对后重新确认撤销")


def manage(db, acct, plan, spec, at, *, safety_only=False):
    from .entry_preparation import prepared
    from .pending_entry import _state
    from .service import event

    step = spec.steps[0]
    saved = state(db, plan, step.id)
    data = deepcopy(saved) if saved else dict(parts=[], triggered=False)
    rows = facts(db, acct, plan, data)
    if _filled(rows):
        data["triggered"] = True
        data.pop("refused", None)

    def save(**extra):
        if data != saved or extra:
            _state(db, plan, step, dict(touch=deepcopy(data), **extra))

    save()
    if acct.snapshot.get("reconcile_next_snapshot") or blocking(db, acct.id):
        return "manage" if data["triggered"] else "wait"
    prep = prepared(db, plan)
    if not prep or not prep.value.get("started_at"):
        return "wait"
    pending = _pending(rows)
    latest = db.get(m.Command, data["latest"]) if data.get("latest") else None
    gate = db.get(m.PlanControl, plan.id)
    cancelled = gate and gate.facts.get("cancel_entry") == plan.approved_version
    invalid = (prep.value.get("invalidation") or {}).get("terminal") == "TREND_INVALIDATED"
    action = "manage" if data["triggered"] else "wait"
    try:
        if cancelled or invalid:
            data["withdrawn"] = True
            save()
        explicit = cancelled or invalid or plan.state == "paused_entries"
        unknown = any(s == "unknown" for s, _, _ in rows)
        if pending and not explicit and not data.get("breach"):
            breach = _breach(acct, spec, step, rows, at)
            if breach:
                data["breach"] = breach
                save(status="needs_review", reason=breach["reason"])
                event(
                    db,
                    acct,
                    "broker_action_blocked",
                    dict(breach, action="withdraw_pending"),
                    plan_id=plan.id,
                    key=f"touch-risk:{plan.id}:{plan.approved_version}",
                )
        if pending and (explicit or data.get("breach")):
            attempt = gate.facts.get("cancel_attempt", 0) if cancelled else 0
            return _cancel(db, acct, plan, spec, step, data, at, rows, attempt=attempt)
        if unknown:
            fail("RECONCILIATION_REQUIRED", "挂单事实待核实")
        if not explicit and not data.get("breach") and latest and latest.state == "rejected":
            if latest.generation is None and (latest.result or {}).get("code") in {
                "MANAGEMENT_CONFLICT",
                "TICKET_CONFLICT",
                "NOT_APPROVED",
                "STALE_EXECUTOR",
                "INVALID_ARGUMENT",
            }:
                fail("TICKET_CONFLICT", "本地授权或票据核对失败，请核实")
            if latest.generation is not None:
                if latest.payload["action"] == "cancel" and not data.get("refused"):
                    fail("CANCEL_FAILED", "券商未确认撤单")
                if not data["triggered"] and latest.payload["action"] == "modify":
                    fail("TICKET_CONFLICT", "改价被拒，请核对原挂单")
                if not data["triggered"] and latest.payload["action"] == "open":
                    data["refused"] = True
                    save(status="needs_review", reason="entry_refused")
        if explicit or data.get("refused") or data.get("breach"):
            if pending:
                return _cancel(db, acct, plan, spec, step, data, at, rows, cleanup=True)
            if not data["triggered"] and (cancelled or invalid):
                plan.state = "expired"
                save(consumed=True, confirmed=True, reason="entry_cancelled", status="completed")
                event(
                    db,
                    acct,
                    "plan_expired",
                    dict(
                        entry_cancelled=True,
                        reason="user_cancelled" if cancelled else "TREND_INVALIDATED",
                    ),
                    plan_id=plan.id,
                    key=f"touch-terminal:{plan.id}:{plan.approved_version}",
                )
            if not data["triggered"]:
                return action
        if safety_only:
            return action
        if data["triggered"]:
            from .coordination import pending_risk

            if (
                not pending
                and rows
                and all(s in {"closed", "cancelled", "unsent", "rejected"} for s, _, _ in rows)
                and not pending_risk(db, acct, plan)
            ):
                if not db.scalar(
                    select(m.Assignment.position_id).where(m.Assignment.plan_id == plan.id).limit(1)
                ):
                    plan.state = "completed"
                    event(
                        db,
                        acct,
                        "plan_completed",
                        {"reason": "verified_flat"},
                        plan_id=plan.id,
                        key=f"flat:{plan.id}:{plan.approved_version}",
                    )
            return action
        if any(s == "cancelled" for s, _, _ in rows):
            fail("RECONCILIATION_REQUIRED", "券商已撤单，禁止自动补挂")
        if any(s == "active" for s, _, _ in rows):
            return action
        if (
            data.get("resizing")
            and pending
            and any(s == "unsent" and o.get("ticket") for s, o, _ in rows)
        ):
            target(db, acct, plan, spec, step, at, pending)
            return _cancel(db, acct, plan, spec, step, data, at, rows, replace=True)
        total, proof = target(db, acct, plan, spec, step, at, pending)
        if data.get("cursor"):
            verify_gap(acct, total, data["cursor"], at)
        _cap(spec, total)
        amounts = allocate(total["lots"], spec.entry_policy.parts, contract(acct, step.intent))
        if pending and (
            amounts != [p["lots"] for p in data["parts"]]
            or any(
                D(o[k]) != D(total.get(k) or 0)
                for s, o, _ in rows
                if s == "pending"
                for k in ("sl", "tp")
            )
        ):
            data["resizing"] = True
            return _cancel(db, acct, plan, spec, step, data, at, rows, replace=True)
        if not pending:
            data["parts"] = [dict(lots=lots) for lots in amounts]
        elif data.get("resizing"):
            data.pop("cursor", None)
        data.pop("resizing", None)
        from .ticket_terms import bind_limits

        bind_limits(data["parts"], total, proof["budget"])
        data["target"] = total
        data["worst_risk"] = proof["budget"]["worst_risk"]
        if at - data.get("evaluated_at", 0) >= 5000 or not saved or saved.get("target") != total:
            data.update(evaluated_at=at, last_confirmed_at=acct.snapshot["captured_at"])
        record(db, plan)
        for index, part in enumerate(data["parts"]):
            if index >= len(rows) or rows[index][0] in {"unsent", "rejected"}:
                return _enqueue(
                    db, acct, plan, spec, step, at, data, index, _part_payload(total, part), proof
                )
            order = rows[index][1]
            if D(order["lots"]) != D(part["lots"]):
                fail("TICKET_CONFLICT", "挂单手数已变化")
            if D(order["open_price"]) != D(total["price"]):
                check_pending_side(
                    dict(total, price=order["open_price"]),
                    acct.snapshot["quotes"][total["symbol"]],
                    at,
                )
                update = _action_for_ticket(
                    acct, step, order["ticket"], "modify", price=total["price"]
                )
                update.update(gtc=True, max_loss_usd=_bound(part, total))
                return _enqueue(db, acct, plan, spec, step, at, data, index, update, proof)
        data.pop("cursor", None)
        save()
    except CapabilityError as exc:
        record(db, plan, reason=exc.code)
        if exc.code in {
            "RECONCILIATION_REQUIRED",
            "TICKET_CONFLICT",
            "CAPTURE_EVIDENCE_GAP",
            "CANCEL_FAILED",
        }:
            save(status="needs_review", reason=exc.code)
    return action
