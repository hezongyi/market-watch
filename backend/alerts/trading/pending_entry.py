"""Lifecycle for a v2 pending-order first entry before it becomes a position."""

from sqlalchemy import select

from ..storage import uid
from . import models as m
from .domain import check_intent, digest, order_hash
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


def manage(db, acct, plan, spec, at, *, preparation=None):
    """Return 'wait'/'stop' to pause normal rule evaluation, or None to continue."""
    if spec.schema_version != 2:
        return None
    entry = next((s for s in spec.steps if s.module == "entry" and s.intent.action == "open"), None)
    if not entry or (entry.condition and entry.condition.capture):
        return None
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, entry.id))
    if row and (row.evidence.get("anchor") or row.evidence.get("filled") or row.evidence.get("confirmed")):
        return None
    cmd = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
        m.Command.version == plan.approved_version, m.Command.step_id == entry.id))
    if cmd is None:
        return "wait" if not preparation and entry.intent.order_type not in {"buy", "sell"} else None
    if cmd.state in {"accepted", "dispatched", "executing", "unknown"}:
        return "wait"
    if cmd.state in {"rejected", "expired"}:
        code = (cmd.result or {}).get("code") or ("entry_command_expired" if cmd.state == "expired" else "entry_command_failed")
        if plan.state != "stopped":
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
    cutoff = min(spec.entry_deadline or spec.expires_at, spec.expires_at)
    live = next((o for o in acct.snapshot.get("orders", []) if o.get("ticket") == ticket), None)
    cancel = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
        m.Command.version == plan.approved_version, m.Command.step_id == "entry-cancel"))
    if cancel and cancel.state == "succeeded":
        _finish_cancel(db, acct, plan, spec, entry, cancel, ticket)
        return "stop"
    if cancel and cancel.state in {"rejected", "expired"}:
        _stop_cancel(db, acct, plan, entry, cancel, ticket)
        return "stop"
    if live and live.get("status") == "pending":
        if cancel:
            return "wait"
        if at < cutoff:
            _state(db, plan, entry, dict(status="pending_entry", ticket=ticket,
                order_type=order.get("order_type"), entry=order.get("open_price"),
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
            request_id=f"entry-cancel:{plan.id}:{plan.approved_version}",
            plan_id=plan.id, version=plan.approved_version, step_id="entry-cancel",
            intent_hash=digest(payload), payload=payload, state="accepted",
            expires_at=at + 30000 if preparation else min(at + 30000, cutoff + 60000), updated_at=at)
        db.add(cancel)
        db.flush()
        _state(db, plan, entry, dict(status="pending_entry", ticket=ticket,
            order_type=order.get("order_type"), entry=order.get("open_price"),
            initial_sl=order.get("sl"), lots=order.get("lots"), filled=False,
            cancelling=True, expires_at=cutoff, reason="ENTRY_EXPIRED"))
        event(db, acct, "command_accepted", {"state": "accepted", "step_id": "entry-cancel"},
              plan_id=plan.id, command_id=cancel.id)
        return "wait"
    history = [o for o in acct.snapshot.get("history", [])
               if o.get("ticket") == ticket and o.get("status") in {"cancelled", "closed"}]
    if not live and history:
        if any(o.get("status") == "cancelled" for o in history):
            plan.state = "expired"
            _state(db, plan, entry, dict(status="completed", reason="entry_cancelled",
                ticket=ticket, consumed=True, confirmed=True, filled=False, expires_at=cutoff))
            event(db, acct, "plan_expired", {"existing_positions_unchanged": True,
                  "entry_cancelled": True, "ticket": ticket}, plan_id=plan.id,
                  key=f"entry-expired:{plan.id}:{plan.approved_version}")
        else:
            plan.state = "stopped"
            _state(db, plan, entry, dict(status="needs_review", reason="entry_ticket_terminal",
                ticket=ticket, filled=False, expires_at=cutoff))
            event(db, acct, "management_blocked",
                  {"reason": "entry_ticket_terminal", "ticket": ticket}, plan_id=plan.id)
        return "stop"
    if acct.snapshot.get("reconcile_next_snapshot"):
        return "wait"
    plan.state = "stopped"
    _state(db, plan, entry, dict(status="needs_review", reason="ENTRY_TICKET_MISSING",
        ticket=ticket, filled=False, expires_at=cutoff))
    event(db, acct, "management_blocked",
          {"reason": "ENTRY_TICKET_MISSING", "ticket": ticket}, plan_id=plan.id)
    return "stop"


def _finish_cancel(db, acct, plan, spec, entry, cancel, ticket):
    cutoff = min(spec.entry_deadline or spec.expires_at, spec.expires_at)
    plan.state = "expired"
    _state(db, plan, entry, dict(status="completed", reason="entry_expired", ticket=ticket,
        consumed=True, confirmed=True, filled=False, expires_at=cutoff, command_id=cancel.id))
    event(db, acct, "plan_expired", {"existing_positions_unchanged": True,
          "entry_cancelled": True, "ticket": ticket}, plan_id=plan.id,
          key=f"entry-expired:{plan.id}:{plan.approved_version}")


def _stop_cancel(db, acct, plan, entry, cancel, ticket):
    plan.state = "stopped"
    _state(db, plan, entry, dict(status="needs_review", reason="expiry_cancellation_failed",
        ticket=ticket, filled=False, command_id=cancel.id))
    event(db, acct, "management_blocked", {"reason": "expiry_cancellation_failed",
          "command_id": cancel.id, "ticket": ticket}, plan_id=plan.id)
