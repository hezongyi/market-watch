"""Cancel/replace only after the original broker ticket is definitively retired."""

from decimal import Decimal as D

from ..capabilities.context import CapabilityError
from . import models as m
from .candle_stop import resolve_entry
from .capture_management import _action_for_ticket, _enqueue
from .domain import FRESH_MS, fail
from .entry_signal import check_pending_side
from .order_target import budget_entry, rolling_entry
from .pending_entry import _state, cancellation_matches
from .service import event


def target(db, acct, plan, spec, step, opening, at, live=None):
    if step.condition.signal and step.condition.signal.trend_pending_v1:
        from .trend_pending import target as rolling_target
        return rolling_target(db, acct, plan, spec, step, at, live)
    payload = opening.payload.copy()
    evidence = resolve_entry(db, acct, plan, step, at)
    payload["sl"] = evidence["sl"]
    budget = budget_entry(acct, spec, step, payload, at, replacing=live)
    payload["lots"] = budget["lots"]
    return payload, {"initial_stop": evidence, "budget": budget}


def cursor(acct, symbol):
    tape = acct.snapshot.get("opening_tapes", {}).get(symbol)
    if tape and tape.get("ticks"):
        return {"epoch": tape["epoch"], "sequence": tape["sequence"], "stamp": tape["ticks"][-1][0]}


def verify_gap(acct, payload, prior, at):
    """The old order may have been cancelled before its acknowledgement arrived."""
    tape = acct.snapshot.get("opening_tapes", {}).get(payload["symbol"])
    if not prior or not tape or tape["epoch"] != prior["epoch"]:
        fail("CAPTURE_EVIDENCE_GAP", "撤换期间缺少连续报价，需核对")
    delta = tape["sequence"] - prior["sequence"]
    if not 0 <= delta <= len(tape["ticks"]) or not tape["ticks"]:
        fail("CAPTURE_EVIDENCE_GAP", "撤换期间缺少报价序列")
    previous = prior["stamp"]
    for stamp, bid, ask in tape["ticks"][len(tape["ticks"]) - delta :]:
        if not previous <= stamp <= min(previous + FRESH_MS, at) or not 0 < D(bid) <= D(ask):
            fail("CAPTURE_EVIDENCE_GAP", "撤换期间报价不连续")
        check_pending_side(payload, dict(observed_at=stamp, bid=bid, ask=ask), stamp)
        previous = stamp
    quote = acct.snapshot.get("quotes", {}).get(payload["symbol"])
    check_pending_side(payload, quote, at)
    if not 0 <= at - previous <= FRESH_MS or any(
        D(tape["ticks"][-1][i]) != D(quote[k]) for i, k in ((1, "bid"), (2, "ask"))
    ):
        fail("CAPTURE_EVIDENCE_GAP", "撤换期间报价和快照不一致")


def maintain(db, acct, plan, spec, step, opening, live, at):
    if acct.snapshot.get("reconcile_next_snapshot"):
        return True
    prior = opening.result["order"]
    ticket = prior["ticket"]
    if any(D(prior[k]) != D(live[k]) for k in ("lots", "sl", "open_price", "tp")) or prior.get(
        "expiration"
    ) != live.get("expiration"):
        _state(db, plan, step, dict(status="needs_review", reason="TICKET_CONFLICT", ticket=ticket))
        plan.state = "stopped"
        event(
            db,
            acct,
            "management_blocked",
            dict(reason="TICKET_CONFLICT", ticket=ticket),
            plan_id=plan.id,
        )
        return True
    reason = "STOP_REPLACE"
    original = True
    try:
        check_pending_side(opening.payload, acct.snapshot["quotes"].get(step.intent.symbol), at)
        original = False
        payload, _ = target(db, acct, plan, spec, step, opening, at, live)
        if (D(payload["price"]) == D(live["open_price"])
                and all(D(payload[k]) == D(live[k]) for k in ("sl", "lots"))):
            return False
    except CapabilityError as error:
        if original and error.code == "ENTRY_LEVEL_PASSED":
            # Broker may already have filled. Never race a pending activation.
            return True
        if rolling_entry(step) and error.code == "ANALYSIS_INPUT_PENDING":
            from .candle_capture import capture_period
            source = step.condition.signal
            start, _ = capture_period(at, source.timeframe, source.calendar)
            if 0 <= at - start < 30000:
                _state(db, plan, step, dict(reason=error.code, confirmation_deadline=start + 30000))
                return True
        reason = error.code
    cancel = _enqueue(
        db,
        acct,
        plan,
        spec,
        step,
        _action_for_ticket(acct, step, ticket, "cancel"),
        "stop-cancel:" + opening.id,
        expires_at=at + 30000,
    )
    _state(
        db,
        plan,
        step,
        dict(
            ticket=ticket,
            status="pending_entry",
            cancelling=True,
            stop_cancel=cancel.id,
            stop_cursor=cursor(acct, step.intent.symbol),
            reason=reason,
        ),
    )
    return True


def replace(db, acct, plan, spec, step, opening, facts, at, cutoff, cancel_due, preparation):
    from .entry_session import require_pending
    from .pending_entry import _finish_cancel
    from .reconciliation import matches

    cancel = db.get(m.Command, facts["stop_cancel"])
    ticket = facts["ticket"]
    snap = acct.snapshot
    live = next((o for o in snap["orders"] if o["ticket"] == ticket), None)
    if (
        live
        and live["status"] == "position"
        and matches(opening.result["order"], live, command_id=opening.id)
    ):
        return None
    if (
        cancel.state not in {"succeeded", "rejected", "expired"}
        or snap.get("reconcile_next_snapshot")
        or (
            not snap.get("complete")
            or snap.get("errors")
            or snap["captured_at"] <= cancel.updated_at
        )
    ):
        return "wait"
    reason = None
    if (
        live
        or cancel.state != "succeeded"
        or not cancellation_matches(opening, cancel)
        or any(o["ticket"] == ticket and o["status"] == "closed" for o in snap["history"])
    ):
        reason = "CANCEL_QUANTITY_CONFLICT"
    elif rolling_entry(step) and facts.get("reason") in {"TREND_INVALIDATED", "TREND_MISSED"}:
        from .trend_pending import consume
        consume(db, acct, plan, step, facts["reason"])
        return "stop"
    elif (
        cancel_due
        or plan.state != "active"
        or plan.version != plan.approved_version
        or at >= cutoff
        or (spec.opening_policy and at >= spec.opening_policy["deadline"])
    ):
        if plan.state == "paused_entries" and at < cutoff:
            _state(db, plan, step, dict(reason="ENTRY_PAUSED"))
        _finish_cancel(db, acct, plan, spec, step, cancel, ticket)
        return "stop"
    else:
        try:
            if (
                spec.opening_policy
                and preparation.value.get("opening_dispatch", {}).get("branch") == "retest"
            ):
                if at >= preparation.value["opening"]["window"]:
                    fail("OPENING_ENDED", "回踩重挂窗口已过")
            if rolling_entry(step) and step.condition.signal.trend_pending_v1.missed == "wait":
                quote = snap["quotes"].get(step.intent.symbol)
                if not quote or quote["observed_at"] <= cancel.updated_at:
                    fail("QUOTE_STALE", "等待撤单确认后的新报价")
            else:
                verify_gap(acct, opening.payload, facts["stop_cursor"], at)
            require_pending(db, acct, step, at)
            payload, calculation = target(db, acct, plan, spec, step, opening, at)
            new = _enqueue(
                db, acct, plan, spec, step, payload, "stop-replace:" + cancel.id, expires_at=calculation.get("execution_deadline", cutoff), calculation=calculation
            )
            _state(
                db,
                plan,
                step,
                dict(
                    ticket=None,
                    entry_command_id=new.id,
                    stop_cancel=None,
                    status="entry_sent",
                    cancelling=False,
                    reason=None,
                ),
            )
            event(
                db,
                acct,
                "initial_stop_replaced",
                dict(previous=ticket, sl=payload["sl"], lots=payload["lots"]),
                plan_id=plan.id,
                command_id=new.id,
            )
            return "wait"
        except CapabilityError as error:
            from .entry_preparation import WAITABLE

            reason = error.code
            if rolling_entry(step) and reason in {"TREND_INVALIDATED", "TREND_MISSED"}:
                from .trend_pending import consume
                consume(db, acct, plan, step, reason)
                return "stop"
            if (rolling_entry(step) and reason == "ENTRY_LEVEL_PASSED") or reason in WAITABLE | {
                "PROTECTION_DISTANCE",
                "ANALYSIS_INPUT_PENDING",
                "SHARE_UNEXECUTABLE",
                "LOT_STEP",
                "GROUP_RISK_LIMIT",
            }:
                _state(
                    db,
                    plan,
                    step,
                    dict(
                        status="waiting",
                        ticket=ticket,
                        cancelling=False,
                        reason=reason,
                        stop_cursor=cursor(acct, step.intent.symbol),
                    ),
                )
                return "wait"
    plan.state = "stopped"
    _state(db, plan, step, dict(status="needs_review", reason=reason))
    event(db, acct, "management_blocked", dict(reason=reason, ticket=ticket), plan_id=plan.id)
    return "stop"
