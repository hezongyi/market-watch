"""Lifecycle for a v2 pending-order first entry before it becomes a position."""

from sqlalchemy import select

from ..storage import uid
from . import models as m
from .domain import ACTIVE, check_intent, digest, order_hash
from .order_target import managed_pending, rolling_entry
from .service import event


def _state(db, plan, step, evidence):
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
    if row is None:
        row = m.ConditionState(plan_id=plan.id, version=plan.approved_version,
                               step_id=step.id, evidence=evidence)
        db.add(row)
    else:
        row.evidence = {**row.evidence, **evidence}
    return row


def _expiry_key(plan, entry, individual):
    prefix = f"entry-expired:{plan.id}:{plan.approved_version}"
    return f"{prefix}:{entry.id}" if individual else prefix


def manage(db, acct, plan, spec, at, *, preparation=None, leg=None, cancel_due=False):
    """Return 'wait'/'stop' to pause normal rule evaluation, or None to continue."""
    if spec.schema_version != 2:
        return None
    entry = spec.steps[leg] if leg is not None else next(
        (s for s in spec.steps if s.module == "entry" and s.intent.action == "open"), None)
    if not entry or (entry.condition and entry.condition.capture):
        return None
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, entry.id))
    if row and any(row.evidence.get(k) for k in ("filled", "anchor", "position_id")):
        return None
    if (row and preparation and leg is None and plan.state == "paused_entries"
            and row.evidence.get("confirmed") and row.evidence.get("reason") == "entry_cancelled"):
        gate = db.get(m.PlanControl, plan.id)
        if gate and (gate.facts.get("cancel_entry") == plan.approved_version
                     or at >= (spec.entry_deadline or spec.expires_at)):
            from .workflow_actions import confirmed_cancellation
            commands = list(db.scalars(select(m.Command).where(m.Command.plan_id == plan.id)))
            if confirmed_cancellation(db, acct, plan, spec, commands):
                plan.state = "expired"
                row.evidence = {**row.evidence, "status": "completed"}
                event(db, acct, "plan_expired", {"entry_cancelled": True, "ticket": row.evidence["ticket"]},
                      plan_id=plan.id, key=_expiry_key(plan, entry, False))
        return "stop"
    if row and row.evidence.get("confirmed"):
        return None
    from .order_target import entry_command
    cmd = entry_command(db,plan.id,plan.approved_version,entry.id)
    if cmd is None:
        return "wait" if not preparation and entry.intent.order_type not in {"buy", "sell"} else None
    if cmd.state in {"accepted", "dispatched", "executing", "unknown"}:
        return "wait"
    if (cmd.state=="rejected" and cmd.generation is None and plan.state=="paused_entries"
            and (cmd.result or {}).get("reason")=="ENTRIES_PAUSED"):
        return "wait"
    if (rolling_entry(entry) and preparation and not cancel_due and cmd.state == "expired"
            and cmd.generation is None and cmd.payload["action"] == "open"
            and plan.state == "active" and plan.version == plan.approved_version
            and at < spec.entry_deadline // 60000 * 60000
            and not (cmd.result or {}).get("order")
            and (not cmd.result or cmd.result.get("code") == "CAPTURE_REQUOTE")):
        from .trend_pending import refresh_unsent
        return refresh_unsent(db, acct, plan, spec, entry, cmd, at)
    if cmd.state in {"rejected", "expired"}:
        # A final, journaled OrderSend refusal cannot consume a second entry.
        # Preflight changes and ambiguous terminal errors still require review.
        result = cmd.result or {}
        reason = result.get("reason")
        if (leg is None and preparation and plan.version == plan.approved_version
                and cmd.state == "rejected" and cmd.generation is not None
                and result.get("journal_recovered") is True and not result.get("order")
                and result.get("intent_hash") == digest(cmd.payload)
                and isinstance(reason, str) and reason in {"MT4 error 133", "MT4 error 134", "MT4 error 147", "MT4 error 148"}
                and not result.get("not_submitted")
                and not db.scalar(select(m.Assignment.position_id).where(m.Assignment.plan_id == plan.id).limit(1))
                and not db.scalar(select(m.Command.id).where(m.Command.plan_id == plan.id,
                    m.Command.id != cmd.id, m.Command.state.in_(ACTIVE)).limit(1))):
            plan.state = "expired"
            _state(db, plan, entry, dict(status="completed", reason="entry_refused",
                command_id=cmd.id, filled=False, consumed=True, confirmed=True))
            event(db, acct, "plan_expired", {"reason": "entry_refused", "broker_reason": reason},
                  plan_id=plan.id, command_id=cmd.id, key=f"entry-refused:{cmd.id}")
            return "stop"
        code = (cmd.result or {}).get("code") or ("entry_command_expired" if cmd.state == "expired" else "entry_command_failed")
        if (leg is None and entry.condition.signal and cmd.generation is None
                and code in {"SOURCE_BINDING_CHANGED", "DRAWING_BINDING_CHANGED"}):
            plan.state = "paused_entries"
            _state(db, plan, entry, dict(status="needs_review",reason=code,command_id=cmd.id))
            event(db, acct, "management_blocked",
                  dict(code=code, message=result.get("message"), step_id=entry.id),
                  plan_id=plan.id, key="entry-review:" + cmd.id)
            return None
        if not row or row.evidence.get("status") != "entry_failed":
            if leg is None:
                plan.state = "stopped"
            _state(db, plan, entry, dict(status="entry_failed", reason=code,
                command_id=cmd.id, filled=False, consumed=False, expires_at=None))
            event(db, acct, "management_blocked",
                  {"reason": "entry_command_failed", "code": code, "step_id": entry.id}, plan_id=plan.id)
        return "stop"
    if entry.intent.order_type in {"buy", "sell"}:
        return None
    if cmd.state != "succeeded":
        return "wait"
    order = (cmd.result or {}).get("order") or {}
    if order.get("status") == "position":
        return None
    if order.get("status") != "pending":
        return None
    ticket = order.get("ticket")
    cutoff = (spec.entry_deadline or spec.expires_at)
    if rolling_entry(entry):
        cutoff = min(cutoff, cmd.payload.get("pending_until") or cutoff)
    if spec.opening_policy:
        from .opening_execution import cancel_retest
        cutoff = min(cutoff, cmd.payload.get("pending_until") or cutoff)
        if preparation and (preparation.value.get("retest_cancel") or
                            cancel_retest(spec.opening_policy, order, acct.snapshot, at)):
            if not preparation.value.get("retest_cancel"):
                preparation.value = {**preparation.value, "retest_cancel":at}
                event(db, acct, "opening_retest_invalid", {"ticket":ticket}, plan_id=plan.id)
            cancel_due = True
    if managed_pending(entry) and row and row.evidence.get("stop_cancel"):
        from .candle_pending import replace
        return replace(db,acct,plan,spec,entry,cmd,row.evidence,at,cutoff,cancel_due,preparation)
    live = next((o for o in acct.snapshot.get("orders", []) if o.get("ticket") == ticket), None)
    cancel_step = "entry-cancel-remainder" if leg == 1 else "entry-cancel"
    cancel = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
        m.Command.version == plan.approved_version, m.Command.step_id == cancel_step))
    if (managed_pending(entry) or (spec.opening_policy and cancel)) and live and live["status"] == "position":
        from .reconciliation import matches
        if matches(order,live,command_id=cmd.id):
            event(db,acct,"opening_cancel_fill",{"ticket":ticket},plan_id=plan.id,
                  key=f"cancel-fill:{cmd.id}")
            return None
        _state(db,plan,entry,dict(status="needs_review",reason="TICKET_CONFLICT",ticket=ticket))
        return "stop"
    if cancel and cancel.state == "succeeded":
        if spec.opening_policy and (live or acct.snapshot.get("reconcile_next_snapshot")
                or not acct.snapshot.get("complete") or acct.snapshot.get("errors")
                or acct.snapshot.get("captured_at",0)<=cancel.updated_at):
            return "wait"
        if spec.opening_policy and any(o["ticket"]==ticket and o["status"]=="closed"
                                         for o in acct.snapshot.get("history", [])):
            _state(db,plan,entry,dict(status="needs_review", reason="CANCEL_QUANTITY_CONFLICT",ticket=ticket))
            return "stop"
        if not cancellation_matches(cmd, cancel):
            _state(db, plan, entry, dict(status="needs_review", reason="CANCEL_QUANTITY_CONFLICT",
                ticket=ticket, command_id=cancel.id, filled=False, confirmed=False))
            event(db, acct, "management_blocked", {"reason": "CANCEL_QUANTITY_CONFLICT", "ticket": ticket},
                  plan_id=plan.id, key=f"cancel-quantity:{cancel.id}")
            return "stop"
        _finish_cancel(db, acct, plan, spec, entry, cancel, ticket, individual=leg is not None)
        return "stop"
    if cancel and cancel.state in {"rejected", "expired"}:
        if cancel.generation is not None and (
                acct.snapshot.get("captured_at",0)<=cancel.updated_at or not acct.snapshot.get("complete")
                or acct.snapshot.get("reconcile_next_snapshot") or acct.snapshot.get("errors")):
            return "wait"
        if live and live.get("status")=="position":
            return "wait"
        _stop_cancel(db, acct, plan, entry, cancel, ticket, individual=leg is not None)
        return "stop"
    if live and live.get("status") == "pending":
        if cancel:
            return "wait"
        from .reconciliation import matches

        if not matches(order, live, command_id=cmd.id):
            if leg is None:
                plan.state = "stopped"
            _state(db, plan, entry, dict(status="needs_review", reason="TICKET_CONFLICT", ticket=ticket))
            event(db, acct, "management_blocked", {"reason": "TICKET_CONFLICT", "ticket": ticket},
                  plan_id=plan.id, key=f"entry-ticket-conflict:{cmd.id}")
            return "stop"
        paused = plan.state == "paused_entries" and leg is None and at < cutoff
        if at < cutoff and not cancel_due and not paused:
            if managed_pending(entry):
                from .candle_pending import maintain
                if maintain(db,acct,plan,spec,entry,cmd,live,at):
                    return "wait"
            _state(db, plan, entry, dict(status="pending_entry", ticket=ticket,
                order_type=order.get("order_type"), entry=live.get("open_price"),
                initial_sl=order.get("sl"), lots=order.get("lots"), filled=False,
                expires_at=cutoff, reason=None))
            from .supervision import record
            record(db, plan, reason="PENDING_ENTRY")
            return "wait"
        payload = {
            "action": "cancel", "symbol": entry.intent.symbol,
            "rule_version": entry.intent.rule_version, "ticket": ticket,
            "expected_order_hash": order_hash(live),
            "expected_identity": digest([live["ticket"], live["order_type"],
                live.get("open_time") or live["broker_time"]]),
            "max_spread": entry.intent.max_spread,
            "max_deviation": entry.intent.max_deviation,
            "max_loss_usd": entry.intent.max_loss_usd,
        }
        check_intent(acct, payload, at, risk_limit=spec.max_account_risk_usd)
        cancel = m.Command(id=uid(), account_id=acct.id,
            request_id=f"{cancel_step}:{plan.id}:{plan.approved_version}",
            plan_id=plan.id, version=plan.approved_version, step_id=cancel_step,
            intent_hash=digest(payload), payload=payload, state="accepted",
            expires_at=at + 30000 if preparation else min(at + 30000, cutoff + 60000), updated_at=at)
        db.add(cancel)
        db.flush()
        _state(db, plan, entry, dict(status="pending_entry", ticket=ticket,
            order_type=order.get("order_type"), entry=live.get("open_price"),
            initial_sl=order.get("sl"), lots=order.get("lots"), filled=False,
            cancelling=True, expires_at=cutoff,
            reason="ENTRY_PAUSED" if paused else "GROUP_EXIT_PRIORITY" if cancel_due else "ENTRY_EXPIRED"))
        event(db, acct, "command_accepted", {"state": "accepted", "step_id": cancel_step},
              plan_id=plan.id, command_id=cancel.id)
        return "wait"
    from .reconciliation import matches

    history = [o for o in acct.snapshot.get("history", []) if o.get("status") in {"cancelled", "closed"}
               and matches(order, o, command_id=cmd.id)]
    if not live and history:
        if any(o.get("status") == "cancelled" for o in history):
            from .reconciliation import inventory
            if (inventory([cmd], acct.snapshot)[3] or any(o["status"] == "closed" for o in history)):
                _state(db, plan, entry, dict(status="needs_review", reason="CANCEL_QUANTITY_CONFLICT",
                    ticket=ticket, filled=False, confirmed=False))
                event(db, acct, "management_blocked", {"reason": "CANCEL_QUANTITY_CONFLICT", "ticket": ticket},
                      plan_id=plan.id, key=f"cancel-quantity:{cmd.id}")
                return "stop"
            if leg is None:
                plan.state = "expired"
            _state(db, plan, entry, dict(status="completed", reason="entry_cancelled",
                ticket=ticket, consumed=True, confirmed=True, filled=False, expires_at=cutoff))
            event(db, acct, "plan_expired", {"existing_positions_unchanged": True,
                  "entry_cancelled": True, "ticket": ticket}, plan_id=plan.id,
                  key=_expiry_key(plan, entry, leg is not None))
        else:
            if leg is None:
                plan.state = "stopped"
            _state(db, plan, entry, dict(status="needs_review", reason="entry_ticket_terminal",
                ticket=ticket, filled=False, expires_at=cutoff))
            event(db, acct, "management_blocked",
                  {"reason": "entry_ticket_terminal", "ticket": ticket}, plan_id=plan.id)
        return "stop"
    if acct.snapshot.get("reconcile_next_snapshot"):
        return "wait"
    if leg is None:
        plan.state = "stopped"
    _state(db, plan, entry, dict(status="needs_review", reason="ENTRY_TICKET_MISSING",
        ticket=ticket, filled=False, expires_at=cutoff))
    event(db, acct, "management_blocked",
          {"reason": "ENTRY_TICKET_MISSING", "ticket": ticket}, plan_id=plan.id)
    return "stop"


def cancellation_matches(opening, cancellation):
    from decimal import Decimal

    original = (opening.result or {}).get("order") or {}
    receipt = (cancellation.result or {}).get("order") or {}
    return (original.get("ticket") == receipt.get("ticket") and receipt.get("status") == "cancelled"
            and Decimal(original.get("lots") or 0) == Decimal(receipt.get("lots") or 0) > 0)


def _finish_cancel(db, acct, plan, spec, entry, cancel, ticket, *, individual=False):
    cutoff = spec.entry_deadline or spec.expires_at
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, entry.id))
    paused = row and row.evidence.get("reason") == "ENTRY_PAUSED"
    gate=db.get(m.PlanControl,plan.id)
    if (paused and not individual and gate and gate.facts.get("cancel_entry")!=plan.approved_version
            and plan.state=="paused_entries"):
        _state(db,plan,entry,dict(status="needs_review",reason="entry_cancelled",
            cancelling=False,ticket=ticket,consumed=True,confirmed=True,filled=False,
            expires_at=cutoff,command_id=cancel.id))
        event(db,acct,"entry_reapproval_required",{"ticket":ticket},plan_id=plan.id,
              key=f"entry-reapproval:{cancel.id}")
        return
    if not individual:
        plan.state = "expired"
    _state(db, plan, entry, dict(status="completed", reason="entry_cancelled" if paused else "entry_expired",
        cancelling=False, ticket=ticket,
        consumed=True, confirmed=True, filled=False, expires_at=cutoff, command_id=cancel.id))
    event(db, acct, "plan_expired", {"existing_positions_unchanged": True,
          "entry_cancelled": True, "ticket": ticket}, plan_id=plan.id,
          key=_expiry_key(plan, entry, individual))


def _stop_cancel(db, acct, plan, entry, cancel, ticket, *, individual=False):
    if not individual:
        # A broker rejection is not proof the original ticket went away.
        # Continue reconciliation without admitting another opening.
        plan.state = "paused_entries"
    _state(db, plan, entry, dict(status="needs_review", reason="expiry_cancellation_failed",
        ticket=ticket, filled=False, command_id=cancel.id))
    event(db, acct, "management_blocked", {"reason": "expiry_cancellation_failed",
          "command_id": cancel.id, "ticket": ticket}, plan_id=plan.id,
          key=f"entry-cancel-failed:{cancel.id}")


def manage_split(db, acct, plan, spec, at, preparation):
    opening = spec.steps[:2]
    command_states = {cmd.step_id: cmd.state for cmd in db.scalars(select(m.Command).where(
        m.Command.plan_id == plan.id, m.Command.version == plan.approved_version,
        m.Command.step_id.in_([step.id for step in opening])))}
    cutoff = spec.entry_deadline
    for index, entry in enumerate(opening):
        if (entry.id not in command_states and
                (at >= cutoff or index == 1 and command_states.get(opening[0].id) in {"rejected", "expired"})):
            state = db.get(m.ConditionState, (plan.id, plan.approved_version, entry.id))
            if not state or not state.evidence.get("entry_skipped"):
                reason = "ENTRY_DEADLINE" if at >= cutoff else "SPLIT_FIRST_FAILED"
                _state(db, plan, entry, {"entry_skipped": True, "reason": reason})
            continue
        if entry.id in command_states:
            manage(db, acct, plan, spec, at, preparation=preparation, leg=index)
            if db.scalar(select(m.Command.id).where(m.Command.plan_id == plan.id,
                    m.Command.version == plan.approved_version, m.Command.state.in_(ACTIVE),
                    m.Command.payload["action"].as_string() == "cancel").limit(1)):
                return True
    if command_states.get(opening[0].id) in {"rejected", "expired"}:
        plan.state = "stopped"
        return True
    if at >= cutoff and not unresolved_split(db, plan, spec) and not db.scalar(select(m.Assignment.position_id).where(
            m.Assignment.plan_id == plan.id, m.Assignment.version == plan.approved_version).limit(1)):
        plan.state = "expired"
        event(db, acct, "plan_expired", {"reason": "entry_deadline", "existing_positions_unchanged": True},
              plan_id=plan.id, key=f"entry-expired:{plan.id}:{plan.approved_version}")
        return True
    return False


def unresolved_split(db, plan, spec):
    """A flat filled leg is insufficient while a sibling could still open."""
    for step in spec.steps[:2]:
        row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
        evidence = row.evidence if row else {}
        if not (evidence.get("filled") or evidence.get("confirmed") or evidence.get("entry_skipped")
                or evidence.get("status") == "entry_failed"):
            return True
    return False


def skip_split_remainder(db, acct, plan, step, reason):
    _state(db, plan, step, {"entry_skipped": True, "reason": reason})
    event(db, acct, "entry_skipped", {"step_id": step.id, "reason": reason}, plan_id=plan.id)


def split_status(db, plan, steps, commands, conditions):
    checks = {row.step_id: row.evidence for row in conditions}
    active_commands = {cmd.step_id: cmd for cmd in commands if cmd.version == plan.approved_version}
    results = []
    for step in steps[:2]:
        intent = step["intent"]
        facts = checks.get(step["id"], {})
        cmd = active_commands.get(step["id"])
        order = ((cmd.result or {}).get("order") or {}) if cmd else {}
        status = cmd.state if cmd else "waiting"
        ticket = facts.get("ticket") or order.get("ticket")
        if facts.get("entry_skipped"):
            status = "skipped"
        elif facts.get("status") == "needs_review":
            status = "needs_review"
        elif facts.get("position_id") and (pos := db.get(m.Position, facts["position_id"])):
            status = {"closed": "closed", "needs_review": "needs_review"}.get(pos.status, "filled")
            ticket = pos.ticket
        elif facts.get("confirmed"):
            status = "cancelled"
        elif status == "succeeded" and order.get("ticket"):
            status = "cancelling" if facts.get("cancelling") else "pending" if order["status"] == "pending" else "unverified"
        results.append(dict(step_id=step["id"], lots=intent["lots"], sl=intent["sl"], tp=intent.get("tp"),
                            state=status, ticket=ticket,
                            reason=facts.get("reason") or ((cmd.result or {}).get("code") if cmd else None)))
    return results
