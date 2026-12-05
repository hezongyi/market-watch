"""Deterministic approved steps. Account locks serialize simultaneous exits."""

from decimal import ROUND_DOWN, Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from .conditions import crossing
from .domain import ACTIVE, blockers, fail, order_hash
from .schemas import PlanSpec, SubmitCommand
from .service import event


def resolve_position(db, acct, plan_id, version, intent):
    payload = intent.model_dump(mode="json", exclude_unset=True)
    if not intent.position_step:
        return payload
    entry = db.scalar(select(m.Command).where(m.Command.plan_id == plan_id, m.Command.version == version,
                         m.Command.step_id == intent.position_step))
    if not entry or entry.state != "succeeded" or not (entry.result or {}).get("order"):
        fail("DEPENDENCY_PENDING", "Original entry has no confirmed broker quantity")
    original = entry.result["order"]
    ticket, expected_lots = original["ticket"], Decimal(original["lots"])
    # Walk only explicit broker-confirmed relationships. Never infer from comments.
    related = list(db.scalars(select(m.Command).where(m.Command.plan_id == plan_id,
                          m.Command.version == version, m.Command.state == "succeeded").order_by(m.Command.updated_at, m.Command.id)))
    visited = set()
    while ticket not in visited:
        visited.add(ticket)
        close = next((c for c in related if c.payload["action"] == "close" and c.payload.get("ticket") == ticket), None)
        if not close:
            break
        result = close.result or {}
        closed = Decimal(result.get("closed_lots", close.payload["lots"]))
        expected_lots -= closed
        if expected_lots <= 0:
            fail("POSITION_CLOSED", "Original position has been fully consumed")
        if not result.get("remaining_ticket") or not result.get("remaining_order"):
            fail("TICKET_RELATION_UNKNOWN", "Partial-close remainder requires broker-confirmed linkage")
        ticket = result["remaining_ticket"]
    order = next((o for o in acct.snapshot.get("orders", []) if o["ticket"] == ticket), None)
    needed_status = "pending" if intent.action == "cancel" else "position"
    if not order or order["status"] != needed_status:
        fail("DEPENDENCY_PENDING", "Entry has not filled or its live position is not synchronized")
    if Decimal(order["lots"]) != expected_lots:
        fail("MANUAL_POSITION_CONFLICT", "Manual position change conflicts with original shares; no replacement entry")
    expected = original
    for cmd in related:
        if cmd.payload.get("ticket") == ticket and cmd.payload["action"] == "modify" and (cmd.result or {}).get("order"):
            expected = cmd.result["order"]
        if (cmd.result or {}).get("remaining_ticket") == ticket:
            expected = cmd.result["remaining_order"]
    if any(Decimal(order[k]) != Decimal(expected[k]) for k in ("sl", "tp")):
        fail("MANUAL_POSITION_CONFLICT", "Protection changed outside this approved management chain")
    payload.pop("position_step", None)
    fraction = payload.pop("original_fraction", None)
    payload.update(ticket=ticket, expected_order_hash=order_hash(order))
    if fraction is not None:
        rule = next(r for r in acct.snapshot["instruments"] if r["symbol"] == intent.symbol)
        lots = Decimal(original["lots"]) * Decimal(fraction)
        step = Decimal(rule["lot_step"])
        # Approved v1 policy is floor-to-step; never round upward to the minimum.
        lots = (lots / step).to_integral_value(rounding=ROUND_DOWN) * step
        if lots < Decimal(rule["lot_min"]) or lots > expected_lots:
            fail("SHARE_UNEXECUTABLE", "Original share is below minimum or exceeds the verified remainder")
        payload["lots"] = str(lots)
    return payload


def tick(db, acct):
    from .bridge import expire_commands
    from .service import submit_command

    expire_commands(db, acct)
    if blockers(acct, now_ms()) or db.scalar(select(m.Command.id).where(m.Command.account_id == acct.id,
                                                                 m.Command.state.in_(ACTIVE))):
        return
    for plan in db.scalars(select(m.Plan).where(m.Plan.account_id == acct.id,
                         m.Plan.state.in_({"active", "paused_entries", "expiring"}))):
        spec = PlanSpec.model_validate(db.get(m.Revision, (plan.id, plan.approved_version)).spec)
        if spec.expires_at <= now_ms():
            pending_expiry = [s for s in spec.steps if s.condition.kind == "expiry" and not db.scalar(
                select(m.Command.id).where(m.Command.plan_id == plan.id, m.Command.version == plan.approved_version,
                                          m.Command.step_id == s.id, m.Command.state == "succeeded"))]
            if not pending_expiry:
                plan.state = "expired"
                event(db, acct, "plan_expired", {"existing_positions_unchanged": True}, plan_id=plan.id)
                continue
            plan.state = "expiring"
        for step in spec.steps:
            if (spec.expires_at <= now_ms()) != (step.condition.kind == "expiry"):
                continue
            if plan.state == "paused_entries" and step.intent.action == "open":
                continue
            if db.scalar(select(m.Command.id).where(m.Command.plan_id == plan.id,
                                 m.Command.version == plan.approved_version, m.Command.step_id == step.id)):
                continue
            if step.condition.kind in {"cross_above", "cross_below"}:
                quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
                if not quote or not 0 <= now_ms() - quote["observed_at"] <= 15_000:
                    continue
                key = (plan.id, plan.approved_version, step.id)
                row = db.get(m.ConditionState, key)
                current = {"price": quote["bid"], "threshold": step.condition.threshold,
                           "threshold_version": f"{plan.approved_version}:{step.condition.threshold}",
                           "observed_at": quote["observed_at"], "source": "mt4_bid_v1"}
                fired = crossing(row.evidence if row else None, current, step.condition.kind)
                if row:
                    row.evidence = current
                else:
                    db.add(m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id, evidence=current))
                if not fired:
                    continue
            try:
                command = submit_command(db, acct, SubmitCommand(account_id=acct.id, plan_id=plan.id,
                    version=plan.approved_version, step_id=step.id,
                    idempotency_key=f"auto:{plan.id}:{plan.approved_version}:{step.id}"), triggered=True)
                event(db, acct, "management_triggered", {"step_id": step.id}, plan_id=plan.id, command_id=command["id"])
                return
            except CapabilityError as error:
                if error.code in {"DEPENDENCY_PENDING", "ENTRIES_PAUSED"}:
                    continue
                plan.state = "stopped"
                event(db, acct, "management_blocked", error.result(), plan_id=plan.id)
                break
