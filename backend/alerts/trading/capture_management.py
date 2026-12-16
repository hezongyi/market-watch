"""Single-entry rolling sell-stop lifecycle for approved candle-capture plans."""

import hashlib
from decimal import Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from .candle_capture import protection_level, tighter_short_stop
from .domain import digest, fail, order_hash
from .order_target import (
    broker_offset,
    contract,
    entry_command,
    fill_bar,
    price,
    risk_size,
    short_target,
)
from .schemas import Action
from .service import event


def _state(db, plan, step):
    key = (plan.id, plan.approved_version, step.id)
    row = db.get(m.ConditionState, key)
    if row is None:
        row = m.ConditionState(plan_id=plan.id, version=plan.approved_version,
                               step_id=step.id, evidence={"status": "waiting"})
        db.add(row)
        db.flush()
    return row


def _enqueue(db, acct, plan, spec, step, payload, key, *, expires_at, first=False):
    suffix = hashlib.sha256(key.encode()).hexdigest()[:12]
    command_step = step.id if first else f"{step.id[:22]}_c{suffix}"
    request_id = f"capture:{plan.id}:{plan.approved_version}:{suffix}"
    existing = db.scalar(select(m.Command).where(m.Command.account_id == acct.id,
                                                  m.Command.request_id == request_id))
    from .commands import register

    normalized = Action.model_validate(payload).model_dump(mode="json", exclude_unset=True)
    expected = digest(normalized)
    if existing:
        if existing.intent_hash != expected:
            fail("IDEMPOTENCY_CONFLICT", "Request ID already has another intent")
        return existing
    return register(db, acct, plan, spec, step, normalized, at=now_ms(), request_id=request_id,
                    command_step=command_step, intent_hash=expected, deadline=expires_at,
                    evidence={"capture_key": key})


def _intent_base(step):
    return {key: value for key, value in step.intent.model_dump(mode="json", exclude_unset=True).items()
            if key not in {"price", "sl", "tp", "entry_policy"}}


def _market_payload(acct, step, stop, lots):
    quote = acct.snapshot["quotes"][step.intent.symbol]
    payload = _intent_base(step)
    payload.update(action="open", order_type="sell", price=quote["bid"], sl=stop,
                   lots=lots)
    return payload


def _action_for_ticket(acct, step, ticket, action, *, price=None, sl=None):
    payload = {key: value for key, value in _intent_base(step).items()
               if key not in {"order_type", "lots", "sizing"}}
    live = next((order for order in acct.snapshot.get("orders", []) if order["ticket"] == ticket), None)
    if live is None:
        fail("TICKET_CONFLICT", "Capture order is no longer present in broker snapshot")
    payload.update(action=action, ticket=ticket, expected_order_hash=order_hash(live))
    if price is not None:
        payload["price"] = str(price)
    if sl is not None:
        payload["sl"] = str(sl)
    return payload


def process(db, acct, plan, spec, step):
    row = _state(db, plan, step)
    state = dict(row.evidence)
    at = now_ms()
    state.pop("waiting_for", None)
    try:
        sent = _advance(db, acct, plan, spec, step, state, at)
    except CapabilityError as error:
        if error.code in {"ANALYSIS_INPUT_PENDING", "QUOTE_STALE", "SPREAD_LIMIT", "DEPENDENCY_PENDING",
                          "PENDING_DISTANCE", "PROTECTION_DISTANCE", "NOT_READY", "SOURCE_NOT_READY"}:
            state["waiting_for"] = error.code
        else:
            state.update(status="needs_review", reason=error.code)
        sent = False
    if state != row.evidence:
        if state["status"] == "needs_review" and state.get("reason") != row.evidence.get("reason"):
            event(db, acct, "management_blocked", {"reason": state["reason"], "ticket": state.get("ticket")},
                  plan_id=plan.id)
        row.evidence = state
    return sent


def _advance(db, acct, plan, spec, step, state, at):
    cutoff = spec.entry_deadline or spec.expires_at
    stopped = at >= cutoff or plan.state != "active"
    cmd = entry_command(db, plan.id, plan.approved_version, step.id)
    if state.get("retired_id") and not state.get("entry_command_id"):
        cmd = None
    if cmd and cmd.state in {"rejected", "expired"}:
        retryable = cmd.state == "expired" and cmd.generation is None
        if (stopped or retryable) and not state.get("triggered"):
            _retire(state, cmd)
            cmd = None
        else:
            state.update(status="needs_review", reason="entry_command_failed")
            return False
    if cmd and cmd.state != "succeeded":
        return False
    order = (cmd.result or {}).get("order") if cmd else None
    if cmd and not order:
        fail("TICKET_CONFLICT", "Entry result missing")
    if order:
        state.update(ticket=order["ticket"], entry_command_id=cmd.id)
    ticket = state.get("ticket")
    snap = acct.snapshot
    if snap.get("reconcile_next_snapshot"):
        state["waiting_for"] = "DEPENDENCY_PENDING"
        return False
    from .reconciliation import matches, same_opening

    live = next((o for o in snap.get("orders", []) if o["ticket"] == ticket), None)
    if live and order and not matches(order, live, command_id=cmd.id):
        fail("TICKET_CONFLICT", "无法确认当前订单属于原入场指令")
    history = [o for o in snap.get("history", []) if order and matches(order, o, command_id=cmd.id)]
    closed = [o for o in history if o["status"] == "closed"]
    if closed or (live and live["status"] == "position") or (order and order["status"] == "position"):
        state.update(filled=True, triggered=True, consumed=True)
    if state.get("filled"):
        from .management import remaining_position

        if not order:
            fail("POSITION_UNVERIFIED", "Missing original entry")
        try:
            ticket, qty, commands = remaining_position(db, plan.id, plan.approved_version, order)
        except CapabilityError as error:
            if error.code != "POSITION_CLOSED":
                raise
            state.update(status="completed", completed_at=at, lots="0")
            plan.state = "completed"
            event(db, acct, "plan_completed", {"ticket": ticket}, plan_id=plan.id)
            return False
        state.update(ticket=ticket, lots=str(qty))
        live = next((o for o in snap["orders"] if o["ticket"] == ticket), None)
        remainder = next((c.result["remaining_order"] for c in reversed(commands)
                          if c.result.get("remaining_ticket") == ticket), None)
        anchor = remainder or order
        closed = [o for o in snap.get("history", []) if o["ticket"] == ticket and o["status"] == "closed"
                  and (matches(order, o, command_id=cmd.id) if remainder is None else same_opening(anchor, o))]
        if not live:
            if (closed and order and
                    sum(Decimal(o["lots"]) for o in closed) == (Decimal(order["lots"]) if ticket == order["ticket"] else qty) and
                    all(o["symbol"] == step.intent.symbol and o["order_type"] == "sell" for o in closed)):
                plan.state = "completed"
                state.update(status="completed", completed_at=at)
                event(db, acct, "plan_completed", {"ticket": ticket}, plan_id=plan.id)
                return False
            fail("POSITION_UNVERIFIED", "Waiting for a verified close or live position")
        if (live["status"] != "position" or not order or live["symbol"] != step.intent.symbol or
                live["order_type"] != "sell" or Decimal(live["lots"]) != qty or Decimal(live["sl"]) <= 0):
            fail("MANUAL_POSITION_CONFLICT", "Position identity or quantity changed")
        if state.get("status") == "needs_review" and state.get("reason") not in {"POSITION_UNVERIFIED", "pending_cancel_failed"}:
            return False
        opened=live.get("open_time") or live["broker_time"]
        if state.get("filled_opened") and state["filled_opened"]!=opened and state.get("filled_ticket")==ticket:
            fail("TICKET_CONFLICT","Filled capture ticket has been reused")
        if remainder and not same_opening(remainder, live):
            fail("TICKET_CONFLICT", "The confirmed remainder has a different opening identity")
        state.update(filled_opened=opened, filled_ticket=ticket)
        state["current_sl"] = live["sl"]
        for confirmed in commands:
            if confirmed.payload.get("ticket") == ticket and confirmed.payload["action"] == "modify":
                state["confirmed_sl"] = confirmed.result["order"]["sl"]
            if confirmed.result.get("remaining_ticket") == ticket:
                state["confirmed_sl"] = confirmed.result["remaining_order"]["sl"]
        return _protect(db, acct, plan, spec, step, state, live, at)
    cancel = db.get(m.Command, state["cancel_command_id"]) if state.get("cancel_command_id") else None
    if cancel:
        if cancel.state in {"rejected", "expired"}:
            fail("pending_cancel_failed", "Cancellation unconfirmed")
        if cancel.state != "succeeded":
            return False
        fact = (cancel.result or {}).get("order") or {}
        if live or fact.get("ticket") != ticket or fact.get("status") != "cancelled":
            fail("pending_cancel_unverified", "Cancellation conflicts with broker snapshot")
        _retire(state, cmd)
        ticket = None
    if ticket and not live:
        if any(o["status"] == "cancelled" for o in history) and stopped:
            _retire(state, cmd)
        else:
            fail("pending_order_missing", "Broker order is missing without approved cancellation")
    if stopped:
        if live and (not order or live["symbol"] != step.intent.symbol or live["order_type"] != "sell_stop"
                     or Decimal(live["lots"]) != Decimal(order["lots"])):
            fail("TICKET_CONFLICT", "Cannot cancel an unrelated order")
        if live:
            if at >= cutoff:
                plan.state = "expiring"
            return _cancel(db, acct, plan, spec, step, state, live, "expiry" if at >= cutoff else "pause")
        if at >= cutoff:
            plan.state = "expired"
            state.update(status="expired", reason="entry_deadline")
            event(db, acct, "plan_expired", {"existing_positions_unchanged": True}, plan_id=plan.id)
        elif state.get("triggered"):
            state.update(status="needs_review", reason="triggered_while_paused")
        else:
            state.update(status="paused")
        return False
    if state["status"] == "needs_review" and state.get("reason") != "pending_order_missing":
        return False
    if live:
        if (not order or live["symbol"] != step.intent.symbol or live["order_type"] != "sell_stop"
                or Decimal(live["lots"]) != Decimal(order["lots"]) or
                Decimal(live["open_price"]) != Decimal(state["entry"]) or
                Decimal(live["sl"]) != Decimal(state["initial_sl"]) or Decimal(live["tp"]) != Decimal(order["tp"])):
            fail("manual_pending_order_conflict", "Pending order differs from target")
        state.update(status="pending")
        state.pop("reason", None)
    quote = snap.get("quotes", {}).get(step.intent.symbol)
    if not quote or not 0 <= at - quote["observed_at"] <= 15000:
        state["waiting_for"] = "QUOTE_STALE"
        return False
    bid = Decimal(quote["bid"])
    if state.get("triggered"):
        return _catchup(db, acct, plan, spec, step, state, bid, at, cutoff)
    return _roll(db, acct, plan, spec, step, state, live, bid, at, cutoff)


def _retire(state, cmd):
    state.update(retired_id=cmd.id, status="waiting")
    for key in ("ticket", "entry_command_id", "cancel_command_id", "update_command_id", "reason"):
        state.pop(key, None)


def _cancel(db, acct, plan, spec, step, state, live, purpose):
    ticket = live["ticket"]
    cmd = _enqueue(db, acct, plan, spec, step, _action_for_ticket(acct, step, ticket, "cancel"),
                   f"cancel:{ticket}:{purpose}", expires_at=now_ms() + 30000)
    state.update(status="canceling", cancel_command_id=cmd.id, cancel_reason=purpose)
    return True

def _catchup(db, acct, plan, spec, step, state, bid, at, cutoff):
    max_chase = Decimal(step.condition.capture.max_chase_atr) * Decimal(state["atr14"])
    remaining = max_chase - abs(bid - Decimal(state["trigger_entry"]))
    if remaining < 0:
        state.update(status="needs_review", reason="market_chase_limit", observed_bid=str(bid))
        return False
    lots = risk_size(acct, step.intent, bid, state["initial_sl"], at)
    payload = _market_payload(acct, step, state["initial_sl"], lots)
    # MT4 requires a positive limit. Sub-tick tolerance permits zero extra ticks.
    tolerance = max(Decimal("0.0000000001"), remaining / 2)
    payload["max_deviation"] = format(min(tolerance, Decimal(step.intent.max_deviation)).quantize(
        Decimal("0.0000000001"), rounding="ROUND_DOWN"), "f")
    cmd = _enqueue(db, acct, plan, spec, step, payload,
                   f"market:{state['trigger_bar_start']}:{state['trigger_entry']}", expires_at=cutoff)
    state.update(status="entry_sent", entry_command_id=cmd.id, entry_type="sell", lots=lots,
                 broker_offset=broker_offset(acct.snapshot), submitted_at=at)
    return True


def _roll(db, acct, plan, spec, step, state, live, bid, at, cutoff):
    from .inputs import candle_capture_sample

    binding = step.condition.capture
    raw = candle_capture_sample(db, binding, at=at)
    if abs(Decimal(raw["quote"]) - bid) > Decimal(step.intent.max_deviation):
        fail("capture_quote_mapping_deviation", "Broker quote differs from approved source")
    if live and state["reference_start"] > raw["reference_start"]:
        fail("SOURCE_BINDING_CHANGED", "Reference regressed")
    same = live and state["reference_start"] == raw["reference_start"]
    if live and (same or bid <= Decimal(state["entry"])):
        target = state
    else:
        target = short_target(acct, step.intent, raw, at)
    data = {k: target[k] for k in ("entry", "initial_sl", "atr14", "reference_start")}
    data["lots"] = target.get("lots") or live["lots"]
    if bid <= Decimal(target["entry"]):
        state.update(triggered=True, trigger_entry=target["entry"], trigger_bar_start=raw["current_bar_start"],
                     status="market_catchup", **data)
        if target is not state:
            state["source"] = raw
        if live:
            return _cancel(db, acct, plan, spec, step, state, live, "catchup")
        return False
    if same:
        return False
    if live and Decimal(live["lots"]) != Decimal(data["lots"]):
        return _cancel(db, acct, plan, spec, step, state, live, "resize")
    if not live:
        payload = _intent_base(step)
        payload.update(price=data["entry"], sl=data["initial_sl"], lots=data["lots"])
        if acct.snapshot.get("pending_expiry_v1"):
            payload["pending_until"] = cutoff
        cmd = _enqueue(db, acct, plan, spec, step, payload, f"entry:{state.get('retired_id', 'first')}",
                       expires_at=cutoff, first=not state.get("retired_id"))
        state.update(status="entry_sent", entry_command_id=cmd.id, entry_type="sell_stop",
                     broker_offset=broker_offset(acct.snapshot), submitted_at=at, native_deadline=payload.get("pending_until"))
    else:
        if all(Decimal(live[k]) == Decimal(data[v]) for k, v in (("open_price", "entry"), ("sl", "initial_sl"))):
            state.update(source=raw, **data)
            return False
        payload = _action_for_ticket(acct, step, live["ticket"], "modify", price=data["entry"], sl=data["initial_sl"])
        cmd = _enqueue(db, acct, plan, spec, step, payload,
                       f"roll:{live['ticket']}:{data['reference_start']}", expires_at=cutoff)
        state.update(status="updating", update_command_id=cmd.id)
    state.update(source=raw, **data)
    return True


def _protect(db, acct, plan, spec, step, state, live, at):
    ticket = live["ticket"]
    if not state.get("fill_checked"):
        start = fill_bar(acct.snapshot, live, step.condition.capture, state)
        if start is None and not live.get("open_time"):
            start = state.get("trigger_bar_start")
        if start is None:
            fail("trigger_candle_unavailable", "Fill time cannot be assigned to a candle")
        state.update(trigger_bar_start=start, trigger_entry=state["entry"], fill_checked=True)
    state.update(status="protection_pending")
    protection_cmd = db.get(m.Command, state.get("protection_command_id")) if state.get("protection_command_id") else None
    if protection_cmd and protection_cmd.state in {"rejected", "expired"}:
        state.update(protection_status="failed", status="needs_review", reason="protection_modify_failed")
        return False
    expected_sl = (state.get("protection_sl") if state.get("protection_status") == "done" else
                   state.get("initial_sl"))
    expected_sl = state.get("confirmed_sl", expected_sl)
    if (expected_sl and (not protection_cmd or protection_cmd.state != "succeeded") and
            Decimal(live["sl"]) != Decimal(expected_sl)):
        if acct.snapshot.get("reconcile_next_snapshot"):
            return False
        state.update(status="needs_review", reason="manual_position_protection_conflict")
        return False
    if protection_cmd and protection_cmd.state == "succeeded":
        if (Decimal(live["sl"]) == Decimal(expected_sl) and
                Decimal(live["sl"]) <= Decimal(state.get("protection_sl", "0"))):
            if state.get("protection_status") != "done":
                event(db, acct, "capture_protected", {"ticket": ticket, "sl": live["sl"]}, plan_id=plan.id)
            state.update(protection_status="done", status="managing")
        elif acct.snapshot.get("reconcile_next_snapshot"):
            return False
        else:
            state.update(protection_status="failed", status="needs_review",
                         reason="protection_receipt_snapshot_mismatch")
        return False
    if state.get("protection_status") in {"sent", "done", "no_improvement", "failed"}:
        state.update(status="managing")
        return False
    frozen = step.condition.capture
    target = state.get("protection_sl")
    if target is None:
        from .candle_capture import capture_period as period
        from .inputs import candle_capture_bar

        active_start = period(at, frozen.timeframe, frozen.calendar)[0]
        if active_start <= state["trigger_bar_start"]:
            return False
        result = candle_capture_bar(db, frozen, state["trigger_bar_start"], at=at)
        target = price(protection_level(result["bar"], result["atr"]), contract(acct, step.intent), up=True)
        state.update(breakout_bar=result["bar"], breakout_atr=result["atr"], protection_sl=target,
                     protection_revision=result["history_revision"])
    if not tighter_short_stop(live["sl"], target):
        state.update(protection_status="no_improvement", status="managing")
        event(db, acct, "capture_protection_noop", {"ticket": ticket, "current_sl": live["sl"],
              "target_sl": target}, plan_id=plan.id)
        return False
    payload = _action_for_ticket(acct, step, ticket, "modify", sl=target)
    cmd = _enqueue(db, acct, plan, spec, step, payload,
                   f"protection:{state['trigger_bar_start']}:{target}",
                   expires_at=max(spec.expires_at, at + 30_000))
    state.update(protection_status="sent", protection_command_id=cmd.id, status="managing")
    return True
