"""Single-entry rolling stop lifecycle for approved candle-capture plans."""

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


def _side(step):
    return step.intent.order_type.split("_")[0]


def _reached(step, value, target):
    return value >= Decimal(target) if _side(step) == "buy" else value <= Decimal(target)


def _state(db, plan, step):
    key = (plan.id, plan.approved_version, step.id)
    row = db.get(m.ConditionState, key)
    if row is None:
        row = m.ConditionState(plan_id=plan.id, version=plan.approved_version,
                               step_id=step.id, evidence={"status": "waiting"})
        db.add(row)
        db.flush()
    return row


def _calculation(sample, budget):
    root = (sample or {}).get("stop_evidence")
    source = (sample or {}).get("source")
    buffer = (sample or {}).get("entry_buffer")
    if not buffer and isinstance(source, dict):
        buffer = source.get("entry_buffer")
    if buffer:
        return {"entry_buffer":buffer, "budget":budget, **({"initial_stop":root} if root else {})}
    return {"initial_stop": root, "budget": budget} if root else None


def _enqueue(db, acct, plan, spec, step, payload, key, *, expires_at, first=False, calculation=None):
    suffix = hashlib.sha256(key.encode()).hexdigest()[:12]
    command_step = step.id if first else f"{step.id[:22]}_c{suffix}"
    request_id = f"capture:{plan.id}:{plan.approved_version}:{suffix}"
    existing = db.scalar(select(m.Command).where(m.Command.account_id == acct.id,
                                                  m.Command.request_id == request_id))
    from .commands import blocking, register
    from .entry_preparation import prepared
    from .supervision import adds_risk

    normalized = Action.model_validate(payload).model_dump(mode="json", exclude_unset=True)
    expected = digest(normalized)
    if existing:
        if existing.intent_hash != expected:
            fail("IDEMPOTENCY_CONFLICT", "Request ID already has another intent")
        return existing
    if adds_risk(normalized) and blocking(db, acct.id):
        fail("DEPENDENCY_PENDING", "等待另一个指令核对")
    return register(db, acct, plan, spec, step, normalized, at=now_ms(), request_id=request_id,
                    command_step=command_step, intent_hash=expected, deadline=expires_at,
                    evidence={"capture_key": key, **(calculation or {})},
                    wait_before_send=bool(prepared(db, plan) and normalized.get("order_type") in {"buy", "sell"}))


def _intent_base(step):
    return {key: value for key, value in step.intent.model_dump(mode="json", exclude_unset=True).items()
            if key not in {"price", "sl", "tp", "entry_policy"}}


def _market_payload(acct, step, stop, lots):
    quote = acct.snapshot["quotes"][step.intent.symbol]
    payload = _intent_base(step)
    payload.update(action="open", order_type=_side(step), price=quote["ask" if _side(step) == "buy" else "bid"], sl=stop,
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


def observe_prepared(db, acct, plan, spec, step, started_at, at):
    """Persist approved-source observations independently of broker readiness."""
    from .candle_capture import capture_period
    from .domain import FRESH_MS
    from .inputs import candle_capture_sample

    row = _state(db, plan, step)
    state = dict(row.evidence)
    if (state.get("filled") or state.get("triggered") or state.get("frozen_trigger") or state["status"] == "needs_review"
            or at >= (spec.entry_deadline or spec.expires_at) or plan.state != "active"):
        return
    binding = step.condition.capture
    try:
        from .entry_signal import capture_sample, observe_capture_close
        if binding.trigger == "close":
            observe_capture_close(db, acct, plan, spec, step, started_at, at, state)
            row.evidence = state
            return
        sample = capture_sample(step, contract(acct, step.intent), candle_capture_sample(db, binding, at=at))
        if step.initial_stop_v1 or step.capture_fixed_sl:
            from .candle_stop import for_step
            root=for_step(db,acct,step,at)
            sample.update(initial_sl=root["sl"],stop_evidence=root)
        seen_at = sample["observed_at"]
        prior = state.get("observed_source")
        if sample["reference_end"] != sample["current_bar_start"]:
            fail("ANALYSIS_INPUT_PENDING", "等待当前周期之前的收盘 K 线确认")
        if not max(started_at, sample["current_bar_start"]) <= seen_at <= at:
            fail("ANALYSIS_INPUT_PENDING", "等待启用后第一笔可验证行情")
        if binding.entry_offset_v1 and prior and prior["reference_start"] == sample["reference_start"]:
            from .entry_signal import check_capture_reference
            check_capture_reference(prior, sample)
        if prior and seen_at < prior["observed_at"]:
            fail("SOURCE_BINDING_CHANGED", "行情观测时间倒退")
        initial_period = capture_period(started_at, binding.timeframe, binding.calendar)[0]
        if (seen_at - (prior["observed_at"] if prior else started_at) > FRESH_MS or
                (prior and sample.get("epoch") != prior.get("epoch")) or
                (not prior and sample["current_bar_start"] != initial_period)):
            fail("CAPTURE_EVIDENCE_GAP", "缺少足够的连续行情来确认首次触发")
        rule = contract(acct, step.intent)
        # During a roll, check the old threshold as well as the newly confirmed
        # reference so a boundary update cannot erase an observed first crossing.
        bid = Decimal(sample["quote"])
        for reference in (prior, sample):
            if not reference or not _reached(step, bid, price(reference["entry"], rule, up=_side(step) == "buy")):
                continue
            entry = price(reference["entry"], rule, up=_side(step) == "buy")
            stop = price(sample["initial_sl"] if step.initial_stop_v1 else reference["initial_sl"], rule, up=_side(step) == "sell")
            state.update(frozen_trigger={"source": reference, "stop_evidence": sample.get("stop_evidence"), "entry": entry, "initial_sl": stop,
                         "observed_at": seen_at, "quote": sample["quote"], "bar_start": sample["current_bar_start"]})
            break
        state["observed_source"] = sample
        if not prior:
            state["activation_reference"] = sample
        state.pop("input_waiting", None)
    except CapabilityError as error:
        if error.code in {"ANALYSIS_INPUT_PENDING", "QUOTE_STALE", "SOURCE_NOT_READY"}:
            state["input_waiting"] = error.code
        else:
            state.update(status="needs_review", reason=error.code)
            event(db, acct, "management_blocked", {"reason": error.code, "step_id": step.id}, plan_id=plan.id,
                  key=f"capture-evidence:{plan.id}:{plan.approved_version}:{error.code}")
    if state != row.evidence:
        row.evidence = state


def process(db, acct, plan, spec, step, *, defer_stop=False):
    row = _state(db, plan, step)
    state = dict(row.evidence)
    if state.get("transferred_to"):
        return False
    at = now_ms()
    state.pop("waiting_for", None)
    try:
        sent = _advance(db, acct, plan, spec, step, state, at, defer_stop)
    except CapabilityError as error:
        from .entry_preparation import WAITABLE, prepared

        if (error.code in {"ANALYSIS_INPUT_PENDING", "QUOTE_STALE", "SPREAD_LIMIT", "DEPENDENCY_PENDING",
                           "PENDING_DISTANCE", "PROTECTION_DISTANCE", "NOT_READY", "SOURCE_NOT_READY"}
                or (error.code in WAITABLE and prepared(db, plan))):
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


def _advance(db, acct, plan, spec, step, state, at, defer_stop=False):
    cutoff = spec.entry_deadline or spec.expires_at
    stopped = at >= cutoff or plan.state != "active"
    cmd = entry_command(db, plan.id, plan.approved_version, step.id)
    if state.get("retired_id") and not state.get("entry_command_id"):
        cmd = None
    if cmd and cmd.state in {"rejected", "expired"}:
        from .entry_preparation import prepared

        stale_before_send = ((cmd.result or {}).get("code") in {"CAPTURE_TRIGGERED", "SOURCE_BINDING_CHANGED"}
                             and bool(prepared(db, plan)))
        retryable = cmd.generation is None and (cmd.state == "expired" or stale_before_send)
        requote = cmd.generation is None and (cmd.result or {}).get("code") == "CAPTURE_REQUOTE"
        if ((stopped or retryable) and not state.get("triggered")) or requote:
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
    pending = state.get("pending_update")
    if pending:
        update = db.get(m.Command, state["update_command_id"])
        if update and update.state == "succeeded":
            state.update(pending)
        elif not state.get("filled"):
            if not update or update.payload.get("ticket") != ticket:
                fail("TICKET_CONFLICT", "挂单改价指令与原票不一致")
            if update.state not in {"expired", "rejected"}:
                return False
            state["replace_after_rejection"] = True
        state.pop("pending_update")
    if state.get("filled"):
        from .order_positions import remaining_position

        if not order:
            fail("POSITION_UNVERIFIED", "Missing original entry")
        try:
            ticket, qty, commands = remaining_position(db, plan.id, plan.approved_version, order)
        except CapabilityError as error:
            if error.code != "POSITION_CLOSED":
                raise
            from .coordination import pending_risk
            if pending_risk(db,acct,plan):
                state.update(status="managing",waiting_for="PENDING_RECONCILIATION")
                return False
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
                    all(o["symbol"] == step.intent.symbol and o["order_type"] == _side(step) for o in closed)):
                from .coordination import pending_risk
                if pending_risk(db,acct,plan):
                    state.update(status="managing",waiting_for="PENDING_RECONCILIATION")
                    return False
                plan.state = "completed"
                state.update(status="completed", completed_at=at)
                event(db, acct, "plan_completed", {"ticket": ticket}, plan_id=plan.id)
                return False
            fail("POSITION_UNVERIFIED", "Waiting for a verified close or live position")
        if (live["status"] != "position" or not order or live["symbol"] != step.intent.symbol or
                live["order_type"] != _side(step) or Decimal(live["lots"]) != qty or Decimal(live["sl"]) <= 0):
            fail("MANUAL_POSITION_CONFLICT", "Position identity or quantity changed")
        if state.get("status") == "needs_review" and state.get("reason") not in {"POSITION_UNVERIFIED", "pending_cancel_failed", "CAPTURE_EVIDENCE_GAP"}:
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
        if spec.schema_version == 2 and (not step.condition.capture.protect_fill or spec.management_due(at)):
            state.update(status="managing", protection_status="disabled")
            return False
        return _protect(db, acct, plan, spec, step, state, live, at, defer_stop)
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
        if live and (not order or live["symbol"] != step.intent.symbol or live["order_type"] != step.intent.order_type
                     or Decimal(live["lots"]) != Decimal(order["lots"])):
            fail("TICKET_CONFLICT", "Cannot cancel an unrelated order")
        if live:
            if at >= cutoff:
                plan.state = "expiring"
            return _cancel(db, acct, plan, spec, step, state, live, "expiry" if at >= cutoff else "pause")
        if at >= cutoff:
            plan.state = "expired"
            newly_expired = state.get("status") != "expired"
            state.update(status="expired", reason="entry_deadline")
            if newly_expired:
                event(db, acct, "plan_expired", {"existing_positions_unchanged": True}, plan_id=plan.id,
                      key=f"capture-entry-expired:{plan.id}:{plan.approved_version}:{step.id}")
        elif state.get("triggered"):
            state.update(status="needs_review", reason="triggered_while_paused")
        else:
            state.update(status="paused")
        return False
    if state["status"] == "needs_review" and state.get("reason") != "pending_order_missing":
        return False
    if live:
        if (not order or live["symbol"] != step.intent.symbol or live["order_type"] != step.intent.order_type
                or Decimal(live["lots"]) != Decimal(order["lots"]) or
                Decimal(live["open_price"]) != Decimal(state["entry"]) or
                Decimal(live["sl"]) != Decimal(state["initial_sl"]) or Decimal(live["tp"]) != Decimal(order["tp"])):
            fail("manual_pending_order_conflict", "Pending order differs from target")
        if state.get("replace_after_rejection"):
            return _cancel(db, acct, plan, spec, step, state, live, "replace")
        state.update(status="pending")
        state.pop("reason", None)
    quote = snap.get("quotes", {}).get(step.intent.symbol)
    if not quote or not 0 <= at - quote["observed_at"] <= 15000:
        state["waiting_for"] = "QUOTE_STALE"
        return False
    bid = Decimal(quote["ask" if _side(step) == "buy" else "bid"])
    if step.condition.capture.trigger == "close":
        from .entry_signal import market_terms, verify_source
        from .order_target import budget_entry
        signal = state.get("frozen_trigger")
        if not signal:
            return False
        if at >= signal["execution_deadline"]:
            plan.state = "expired"
            state.update(status="expired", reason="ENTRY_WINDOW_MISSED")
            event(db, acct, "plan_expired", {"reason": "ENTRY_WINDOW_MISSED"}, plan_id=plan.id,
                  key=f"signal-expired:{plan.id}:{plan.approved_version}")
            return False
        state["comparison"] = verify_source(db, acct, step, at, signal)
        terms = market_terms(signal, quote, contract(acct, step.intent), step.intent,
                             step.condition.capture.max_chase_atr, at)
        payload = {**_market_payload(acct, step, signal["initial_sl"], step.intent.lots), **terms}
        budget = budget_entry(acct, spec, step, payload, at)
        payload["lots"] = budget["lots"]
        cmd = _enqueue(db, acct, plan, spec, step, payload, "confirmed-close", expires_at=signal["execution_deadline"], first=True,
                       calculation=_calculation(signal, budget))
        state.update(status="entry_sent", entry_command_id=cmd.id, entry_type=_side(step),
                     lots=payload["lots"], broker_offset=broker_offset(snap), submitted_at=at)
        return True
    if state.get("triggered"):
        return _catchup(db, acct, plan, spec, step, state, bid, at, cutoff)
    from .entry_preparation import prepared

    preparation = prepared(db, plan)
    if preparation:
        frozen = state.get("frozen_trigger")
        if frozen:
            source = frozen["source"]
            if live:
                # Preserve the current ticket's expected prices until the
                # cancellation receipt is verified.
                return _cancel(db, acct, plan, spec, step, state, live, "catchup")
            state.update(triggered=True, trigger_entry=frozen["entry"], trigger_bar_start=frozen["bar_start"],
                         source=source, entry=frozen["entry"], initial_sl=frozen["initial_sl"], atr14=source["atr14"],
                         reference_start=source["reference_start"], status="market_catchup")
            return _catchup(db, acct, plan, spec, step, state, bid, at, cutoff)
        if state.get("input_waiting") or not state.get("observed_source"):
            if live and step.initial_stop_v1:
                return _cancel(db,acct,plan,spec,step,state,live,"resize")
            state["waiting_for"] = state.get("input_waiting") or "ANALYSIS_INPUT_PENDING"
            return False
    return _roll(db, acct, plan, spec, step, state, live, bid, at, cutoff,
                 observed=state.get("observed_source") if preparation else None)


def _retire(state, cmd):
    state.update(retired_id=cmd.id, status="waiting")
    for key in ("ticket", "entry_command_id", "cancel_command_id", "update_command_id", "pending_update", "replace_after_rejection", "reason"):
        state.pop(key, None)


def _cancel(db, acct, plan, spec, step, state, live, purpose):
    ticket = live["ticket"]
    cmd = _enqueue(db, acct, plan, spec, step, _action_for_ticket(acct, step, ticket, "cancel"),
                   f"cancel:{ticket}:{purpose}", expires_at=now_ms() + 30000)
    state.update(status="canceling", cancel_command_id=cmd.id, cancel_reason=purpose)
    return True

def verify_breakout(db, step, frozen, at):
    from .inputs import candle_capture_bar

    prior = frozen["source"]
    current = candle_capture_bar(db, step.condition.capture, prior["reference_start"], at=at)
    from .entry_signal import verify_capture_offset
    verify_capture_offset(db, step.condition.capture, current, prior, at)
    if (current["history_revision"] != prior.get("history_revision")
            or Decimal(current["atr"]) != Decimal(prior["atr14"])
            or any(Decimal(str(current["bar"][k])) != Decimal(str(prior["reference_bar"][k]))
                   for k in ("high", "low"))):
        fail("SOURCE_BINDING_CHANGED", "突破参考柱已修订，停止补入")


def _catchup(db, acct, plan, spec, step, state, bid, at, cutoff):
    if state.get("frozen_trigger"):
        verify_breakout(db, step, state["frozen_trigger"], at)
    max_chase = Decimal(step.condition.capture.max_chase_atr) * Decimal(state["atr14"])
    remaining = max_chase - abs(bid - Decimal(state["trigger_entry"]))
    if remaining < 0:
        state.update(status="needs_review", reason="market_chase_limit", observed_bid=str(bid))
        return False
    # MT4 requires a positive limit. Sub-tick tolerance permits zero extra ticks.
    tolerance = max(Decimal("0.0000000001"), remaining / 2)
    deviation = min(tolerance, Decimal(step.intent.max_deviation)).quantize(
        Decimal("0.0000000001"), rounding="ROUND_DOWN")
    if bid - deviation <= 0:
        fail("DEVIATION_LIMIT", "Price is outside the approved catch-up band")
    if spec.schema_version == 2:
        from .order_target import budget_entry
        terms = {"price": str(bid), "sl": state["initial_sl"], "order_type": _side(step), "max_deviation": str(deviation)}
        budget = budget_entry(acct, spec, step, terms, at)
        lots = budget["lots"]
    else:
        lots = risk_size(acct, step.intent, bid - deviation, state["initial_sl"], at)
    payload = _market_payload(acct, step, state["initial_sl"], lots)
    payload["max_deviation"] = format(deviation, "f")
    cmd = _enqueue(db, acct, plan, spec, step, payload,
                   f"market:{state['trigger_bar_start']}:{state['trigger_entry']}:{state.get('retired_id', 'first')}",
                   expires_at=cutoff, calculation=_calculation(state.get("frozen_trigger") or state.get("source"), budget)
                   if spec.schema_version == 2 else None)
    state.update(status="entry_sent", entry_command_id=cmd.id, entry_type=_side(step), lots=lots,
                 broker_offset=broker_offset(acct.snapshot), submitted_at=at)
    return True


def _roll(db, acct, plan, spec, step, state, live, bid, at, cutoff, *, observed=None):
    from .inputs import candle_capture_sample

    binding = step.condition.capture
    from .entry_signal import capture_sample
    raw = observed if observed is not None else capture_sample(step, contract(acct, step.intent), candle_capture_sample(db, binding, at=at))
    if abs(Decimal(raw["quote"]) - Decimal(acct.snapshot["quotes"][step.intent.symbol]["bid"])) > Decimal(step.intent.max_deviation):
        fail("capture_quote_mapping_deviation", "Broker quote differs from approved source")
    if live and state["reference_start"] > raw["reference_start"]:
        fail("SOURCE_BINDING_CHANGED", "Reference regressed")
    calculation = None
    same = live and state["reference_start"] == raw["reference_start"]
    if step.initial_stop_v1 or step.capture_fixed_sl:
        from .candle_stop import for_step
        root=for_step(db,acct,step,at)
        raw=dict(raw,initial_sl=root["sl"],stop_evidence=root)
        same=False  # Account capacity can change even when the candle does not.
    if live and (same or _reached(step, bid, state["entry"])):
        target = state
    else:
        if spec.schema_version == 2:
            from .order_target import budget_entry
            payload = {"price": raw["entry"], "sl": raw["initial_sl"]}
            try:
                budget = budget_entry(acct, spec, step, payload, at, replacing=live)
                lots = budget["lots"]
                calculation = _calculation(raw, budget)
            except CapabilityError:
                if live and (step.initial_stop_v1 or step.capture_fixed_sl):
                    return _cancel(db,acct,plan,spec,step,state,live,"resize")
                raise
            target = {**raw, "lots": lots}
        else:
            target = short_target(acct, step.intent, raw, at)
    data = {k: target[k] for k in ("entry", "initial_sl", "atr14", "reference_start")}
    data["lots"] = target.get("lots") or live["lots"]
    if observed is not None and _reached(step, bid, target["entry"]):
        fail("PENDING_DISTANCE", "券商报价已到挂单价，等待批准来源确认")
    if _reached(step, bid, target["entry"]):
        state.update(triggered=True, trigger_entry=target["entry"], trigger_bar_start=raw["current_bar_start"],
                     status="market_catchup", **data)
        if target is not state:
            state["source"] = raw
        if live:
            return _cancel(db, acct, plan, spec, step, state, live, "catchup")
        return False
    if same:
        return False
    if live and (Decimal(live["lots"]) != Decimal(data["lots"]) or (step.initial_stop_v1 and Decimal(live["sl"]) != Decimal(data["initial_sl"]))):
        return _cancel(db, acct, plan, spec, step, state, live, "resize")
    if not live:
        payload = _intent_base(step)
        payload.update(price=data["entry"], sl=data["initial_sl"], lots=data["lots"])
        if (not acct.snapshot.get("split_pending_expiry_v1" if _side(step) == "buy" else "pending_expiry_v1")
                or not acct.snapshot.get("pending_expiry_receipt_v1")):
            fail("PENDING_EXPIRY_UNVERIFIED", "当前 MT4 桥接尚不能核验券商原生挂单到期时间")
        payload["pending_until"] = cutoff
        cmd = _enqueue(db, acct, plan, spec, step, payload, f"entry:{state.get('retired_id', 'first')}",
                       expires_at=cutoff, first=not state.get("retired_id"), calculation=calculation)
        state.update(status="entry_sent", entry_command_id=cmd.id, entry_type=step.intent.order_type,
                     broker_offset=broker_offset(acct.snapshot), submitted_at=at, native_deadline=payload.get("pending_until"))
    else:
        if all(Decimal(live[k]) == Decimal(data[v]) for k, v in (("open_price", "entry"), ("sl", "initial_sl"))):
            state.update(source=raw, **data)
            return False
        payload = _action_for_ticket(acct, step, live["ticket"], "modify", price=data["entry"], sl=data["initial_sl"])
        cmd = _enqueue(db, acct, plan, spec, step, payload,
                       f"roll:{live['ticket']}:{data['reference_start']}", expires_at=cutoff, calculation=calculation)
        state.update(status="updating", update_command_id=cmd.id, pending_update=dict(source=raw, **data))
        return True
    state.update(source=raw, **data)
    return True


def _protection_evidence(state):
    bar = state.get("breakout_bar") or {}
    return {**{key: state[key] for key in ("breakout_atr", "protection_sl", "protection_revision") if key in state},
            "breakout_bar": {key: bar[key] for key in ("source_confirmed", "start", "end", "high","low") if key in bar}}


def _protect(db, acct, plan, spec, step, state, live, at, defer_stop=False):
    ticket = live["ticket"]
    if not state.get("fill_checked"):
        start = fill_bar(acct.snapshot, live, step.condition.capture, state)
        if start is None and spec.schema_version == 1 and not live.get("open_time"):
            start = state.get("trigger_bar_start")
        if start is None:
            fail("trigger_candle_unavailable", "Fill time cannot be assigned to a candle")
        state.update(trigger_bar_start=start, trigger_entry=state["entry"], fill_checked=True)
    state.update(status="protection_pending")
    protection_cmd = db.get(m.Command, state.get("protection_command_id")) if state.get("protection_command_id") else None
    if (protection_cmd and protection_cmd.state == "rejected" and protection_cmd.generation is None
            and (protection_cmd.result or {}).get("code") == "PROTECTION_DISTANCE"):
        state.update(protection_retry=protection_cmd.id, protection_status="waiting")
        state.pop("protection_command_id")
        protection_cmd = None
    if protection_cmd and protection_cmd.state in {"rejected", "expired"}:
        state.update(protection_status="failed", status="needs_review", reason="protection_modify_failed")
        return False
    expected_sl = (state.get("protection_sl") if state.get("protection_status") == "done" else
                   state.get("initial_sl"))
    expected_sl = state.get("confirmed_sl", expected_sl)
    def at_least_as_tight(reference):
        current, baseline = Decimal(live["sl"]), Decimal(reference)
        return current >= baseline if _side(step) == "buy" else current <= baseline

    if (expected_sl and (not protection_cmd or protection_cmd.state != "succeeded") and
            Decimal(live["sl"]) != Decimal(expected_sl) and
            not (spec.schema_version == 2 and at_least_as_tight(expected_sl))):
        if acct.snapshot.get("reconcile_next_snapshot"):
            return False
        state.update(status="needs_review", reason="manual_position_protection_conflict")
        return False
    if protection_cmd and protection_cmd.state == "succeeded":
        if (state.get("protection_sl") and at_least_as_tight(state["protection_sl"]) and
                (Decimal(live["sl"]) == Decimal(expected_sl) or
                 (spec.schema_version == 2 and at_least_as_tight(expected_sl)))):
            if state.get("protection_status") != "done":
                event(db, acct, "capture_protected", {"ticket": ticket, "sl": live["sl"], "step_id": step.id,
                      "version": protection_cmd.version, "side":_side(step), "protection_evidence": _protection_evidence(state)},
                      plan_id=plan.id, command_id=protection_cmd.id)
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
        if spec.schema_version == 2:
            from .entry_signal import capture_levels
            target = capture_levels(result["bar"], result["atr"], _side(step), contract(acct, step.intent))["initial_sl"]
        else:
            target = price(protection_level(result["bar"], result["atr"]), contract(acct, step.intent), up=True)
        state.update(breakout_bar=result["bar"], breakout_atr=result["atr"], protection_sl=target,
                     protection_revision=result["history_revision"])
    if not (Decimal(target) > Decimal(live["sl"]) if _side(step) == "buy" else tighter_short_stop(live["sl"], target)):
        state.update(protection_status="no_improvement", status="managing")
        event(db, acct, "capture_protection_noop", {"ticket": ticket, "current_sl": live["sl"],
              "target_sl": target, "step_id": step.id, "version": plan.approved_version,
              "side":_side(step), "protection_evidence": _protection_evidence(state)}, plan_id=plan.id)
        return False
    if defer_stop:
        state.update(protection_status="candidate")
        return False
    payload = _action_for_ticket(acct, step, ticket, "modify", sl=target)
    cmd = _enqueue(db, acct, plan, spec, step, payload,
                   f"protection:{state['trigger_bar_start']}:{target}:{state.get('protection_retry', 'first')}",
                   expires_at=(spec.expires_at or at+30000) if spec.schema_version == 2 else max(spec.expires_at, at + 30_000))
    state.update(protection_status="sent", protection_command_id=cmd.id, status="managing")
    return True


def inherited_stop(db, acct, plan, spec, alias, at, *, defer=True):
    """A prior fill authorizes only one tightening. Never evaluate the entry again."""
    from .handoff import verified_order
    from .revisions import owner
    from .schemas import PlanSpec

    row = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
    guard = row.evidence.get("fill_guard") if row else None
    if not guard or guard["state"].get("protection_status") in {"done", "no_improvement", "failed"}:
        return None
    pid = spec.positions[alias]
    pos = db.get(m.Position, pid)
    if not pos or pos.status == "closed":
        return None
    grant = owner(db, acct, pid)
    if (not grant or grant.plan_id != plan.id or grant.version != plan.approved_version
            or row.evidence.get("position_id") != pid):
        return None
    original = db.get(m.Revision, (plan.id, guard["version"]))
    source = next(s for s in PlanSpec.model_validate(original.spec).steps if s.id == guard["step_id"])
    step = source.model_copy(update={"id": alias})
    state = dict(guard["state"])
    try:
        live = verified_order(db, acct, pos)
        sent = _protect(db, acct, plan, spec, step, state, live, at, defer_stop=defer)
    except CapabilityError as error:
        row.evidence = {**row.evidence, "guard_waiting": error.code}
        return None
    row.evidence = {**row.evidence, "ticket": pos.ticket, "guard_waiting": None,
                    "fill_guard": {**guard, "state": state}}
    if not defer:
        return sent
    if state.get("protection_status") == "candidate":
        return step, {"stop": state["protection_sl"], "inherited": True}
    return None
