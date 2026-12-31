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
    facts = {}
    if rolling_entry(step):
        row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
        facts = row.evidence if row else {}
        if facts.get("verified_price"):
            prior = dict(prior, open_price=facts["verified_price"])
        if facts.get("reprice_id"):
            edit = db.get(m.Command, facts["reprice_id"])
            if edit.state not in {"succeeded", "expired", "rejected"} or (
                edit.generation is not None and acct.snapshot["captured_at"] <= edit.updated_at
            ):
                return True
            if edit.state == "succeeded":
                prior = dict(prior, open_price=edit.payload["price"])
            facts = _state(
                db,
                plan,
                step,
                dict(
                    reprice_id=None,
                    last_edit=edit.id,
                    verified_price=prior["open_price"],
                    reprice_failed=edit.state == "rejected",
                ),
            ).evidence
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
        check_pending_side(
            dict(opening.payload, price=prior["open_price"]),
            acct.snapshot["quotes"].get(step.intent.symbol),
            at,
        )
        original = False
        payload, calculation = target(db, acct, plan, spec, step, opening, at, live)
        if rolling_entry(step) and calculation.get("budget"):
            budget = calculation["budget"]
            estimate = dict(
                price=payload["price"],
                sl=payload["sl"],
                lots=payload["lots"],
                risk=budget["worst_risk"],
                fee=budget.get("fee_usd"),
                factor=budget.get("limiting_factor"),
                ticket=ticket,
                available=budget.get("available"),
                account_risk=budget.get("account_risk"),
                period_end=calculation["period_end"],
            )
            previous = facts.get("rolling_estimate") or {}
            if (
                any(previous.get(k) != v for k, v in estimate.items())
                or at - previous.get("at", 0) >= 10000
            ):
                _state(db, plan, step, dict(rolling_estimate=dict(estimate, at=at)))
        if D(payload["price"]) == D(live["open_price"]) and all(
            D(payload[k]) == D(live[k]) for k in ("sl", "lots")
        ):
            return False
        if (
            rolling_entry(step)
            and not facts.get("reprice_failed")
            and can_reprice(acct, step, live, payload, at)
        ):
            edit = _enqueue(
                db,
                acct,
                plan,
                spec,
                step,
                dict(
                    _action_for_ticket(acct, step, ticket, "modify", price=payload["price"]),
                    expected_expiration=payload["pending_until"],
                ),
                "reprice:" + (facts.get("last_edit") or opening.id),
                expires_at=calculation["execution_deadline"],
                calculation=calculation,
            )
            _state(db, plan, step, dict(status="pending_entry", ticket=ticket, reprice_id=edit.id))
            event(
                db,
                acct,
                "rolling_reprice",
                dict(ticket=ticket, price=payload["price"], reason="STOP_REPLACE"),
                plan_id=plan.id,
                command_id=edit.id,
            )
            return True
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
    if rolling_entry(step):
        event(
            db,
            acct,
            "rolling_cancel",
            dict(ticket=ticket, reason=reason),
            plan_id=plan.id,
            command_id=cancel.id,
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


def cancel_ready(db, acct, step, live, reason, at):
    from .domain import blockers
    from .entry_session import closed

    snap = acct.snapshot
    symbol = step.intent.symbol
    rule = next((r for r in snap["instruments"] if r["symbol"] == symbol), None)
    if not rule or not rule["trade_allowed"] or blockers(acct, at):
        return False
    if symbol in snap.get("broker_halts", {}) or closed(db, acct, step, at):
        return False
    if reason == "MT4 error 145":
        quote = snap["quotes"].get(symbol)
        if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
            return False
        market = D(quote["ask" if live["order_type"].startswith("buy") else "bid"])
        return abs(market - D(live["open_price"])) > D(rule["freeze_distance"])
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
    if (
        rolling_entry(step)
        and live
        and live["status"] == "pending"
        and cancel.state in {"expired", "rejected"}
        and matches(opening.result["order"], live, command_id=opening.id)
    ):
        from .domain import digest, order_hash

        result = cancel.result or {}
        proven_refusal = (
            cancel.state == "rejected"
            and result.get("journal_recovered") is True
            and not result.get("order")
            and result.get("intent_hash") == digest(cancel.payload)
            and (
                result.get("not_submitted")
                or result.get("reason")
                in {"MT4 error 132", "MT4 error 133", "MT4 error 145", "MT4 error 146"}
            )
        )
        if cancel.payload["expected_order_hash"] != order_hash(live) or (
            cancel.generation is not None and not proven_refusal
        ):
            _state(db, plan, step, dict(status="needs_review", reason="CANCEL_UNVERIFIED"))
            return "wait"
        if facts.get("retried_cancel_ticket") == ticket:
            _state(db, plan, step, dict(status="needs_review", reason="CANCEL_RETRY_EXHAUSTED"))
            return "wait"
        if at - cancel.updated_at < 30000 or not cancel_ready(
            db, acct, step, live, result.get("reason"), at
        ):
            return "wait"
        retry = _enqueue(
            db,
            acct,
            plan,
            spec,
            step,
            _action_for_ticket(acct, step, ticket, "cancel"),
            "retry-cancel:" + cancel.id,
            expires_at=at + 30000,
        )
        _state(
            db,
            plan,
            step,
            dict(stop_cancel=retry.id, cancelling=True, retried_cancel_ticket=ticket),
        )
        return "wait"
    reason = None
    if (
        live
        or cancel.state != "succeeded"
        or not cancellation_matches(opening, cancel)
        or any(o["ticket"] == ticket and o["status"] == "closed" for o in snap["history"])
    ):
        reason = "CANCEL_QUANTITY_CONFLICT"
    elif rolling_entry(step) and facts.get("reason") == "TREND_COVERAGE_UNKNOWN":
        status = preparation.value.get("invalidation") if preparation else None
        if (status or {}).get("terminal") == "TREND_INVALIDATED":
            from .trend_pending import consume

            consume(db, acct, plan, step, "TREND_INVALIDATED")
            return "stop"
        plan.state = "paused_entries" if at < cutoff else "stopped"
        _state(db, plan, step, dict(status="needs_review", cancelling=False))
        return "stop"
    elif rolling_entry(step) and facts.get("reason") in {
        "TREND_INVALIDATED",
        "TREND_MISSED",
        "TREND_WINDOW_SHORT",
    }:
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
                db,
                acct,
                plan,
                spec,
                step,
                payload,
                "stop-replace:" + cancel.id,
                expires_at=calculation.get("execution_deadline", cutoff),
                calculation=calculation,
            )
            _state(
                db,
                plan,
                step,
                dict(
                    ticket=None,
                    entry_command_id=new.id,
                    last_edit=None,
                    verified_price=None,
                    reprice_failed=False,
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
            if rolling_entry(step) and reason == "TREND_COVERAGE_UNKNOWN":
                plan.state = "paused_entries"
                _state(db, plan, step, dict(status="needs_review", cancelling=False, reason=reason))
                return "stop"
            if rolling_entry(step) and reason in {
                "TREND_INVALIDATED",
                "TREND_MISSED",
                "TREND_WINDOW_SHORT",
            }:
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


def can_reprice(acct, step, live, payload, at):
    from .order_target import contract

    if (
        not acct.snapshot.get("pending_modify_expiry_v1")
        or acct.snapshot.get("agent_build") not in {"rolling-2", "rolling-3"}
        or live["status"] != "pending"
        or live.get("expiration") != payload.get("pending_until")
        or any(D(live[k]) != D(payload.get(k) or 0) for k in ("sl", "tp", "lots"))
    ):
        return False
    rule = contract(acct, step.intent)
    quote = acct.snapshot["quotes"][step.intent.symbol]
    buy = live["order_type"].startswith("buy")
    market = D(quote["ask" if buy else "bid"])
    distance = max(D(rule["freeze_distance"]), D(rule["stop_distance"]))
    return (
        0 <= at - quote["observed_at"] <= FRESH_MS
        and abs(market - D(live["open_price"])) > D(rule["freeze_distance"])
        and abs(market - D(payload["price"])) > distance
    )


def recheck_modify(db, acct, cmd, spec, at):
    from .order_target import entry_command
    from .reconciliation import matches

    step = spec.steps[0]
    plan = db.get(m.Plan, cmd.plan_id)
    row = db.get(m.ConditionState, (plan.id, cmd.version, step.id))
    opening = entry_command(db, plan.id, cmd.version, step.id)
    live = next((o for o in acct.snapshot["orders"] if o["ticket"] == cmd.payload["ticket"]), None)
    if (
        not row
        or row.evidence.get("reprice_id") != cmd.id
        or not opening
        or not live
        or live["status"] != "pending"
        or not matches(opening.result["order"], live, command_id=opening.id)
    ):
        fail("TICKET_CONFLICT", "改价前原票已变化")
    payload, evidence = target(db, acct, plan, spec, step, opening, at, live)
    if (
        not can_reprice(acct, step, live, payload, at)
        or payload["pending_until"] != cmd.payload.get("expected_expiration")
        or D(payload["price"]) != D(cmd.payload["price"])
        or cmd.expires_at > evidence["execution_deadline"]
    ):
        fail("CAPTURE_REQUOTE", "改价依据已变化")
