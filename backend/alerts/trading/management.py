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
    consumed = set()
    while True:
        # MT4 may retain the ticket after several partial closes. Follow each
        # receipt once, using the confirmed remainder quantity to order a chain
        # even when two receipt timestamps have the same millisecond.
        candidates = [c for c in related if c.id not in consumed and
                      c.payload["action"] == "close" and c.payload.get("ticket") == ticket]
        close = next((c for c in candidates if
                      Decimal((c.result or {}).get("closed_lots", c.payload["lots"])) == expected_lots or
                      ((c.result or {}).get("remaining_order") and
                       Decimal(c.result["remaining_order"]["lots"]) == expected_lots -
                       Decimal(c.result.get("closed_lots", c.payload["lots"])))), None)
        if not close:
            if candidates:
                fail("TICKET_RELATION_UNKNOWN", "Close receipts do not form a verified quantity chain")
            break
        consumed.add(close.id)
        result = close.result or {}
        expected_lots -= Decimal(result.get("closed_lots", close.payload["lots"]))
        if expected_lots <= 0:
            fail("POSITION_CLOSED", "Original position has been fully consumed")
        if not result.get("remaining_ticket") or not result.get("remaining_order"):
            fail("TICKET_RELATION_UNKNOWN", "Partial-close remainder requires broker-confirmed linkage")
        ticket = result["remaining_ticket"]
    order = next((o for o in acct.snapshot.get("orders", []) if o["ticket"] == ticket), None)
    statuses = {"pending"} if intent.action == "cancel" else (
        {"pending", "position"} if intent.action == "modify" else {"position"})
    if not order or order["status"] not in statuses:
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
    if intent.sl_policy == "entry_break_even_v1":
        payload["sl"] = original["open_price"]
    payload.pop("sl_policy", None)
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
            pending_expiry = []
            failed_expiry = False
            for expiry in (s for s in spec.steps if s.condition.kind == "expiry"):
                command = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
                    m.Command.version == plan.approved_version, m.Command.step_id == expiry.id))
                skip_key = f"expiry:{plan.id}:{plan.approved_version}:{expiry.id}"
                if command and command.state in {"rejected", "expired"}:
                    plan.state = "stopped"
                    failed_expiry = True
                    event(db, acct, "management_blocked", {"reason": "expiry_cancellation_failed",
                          "command_id": command.id, "unresolved_pending_order": True}, plan_id=plan.id)
                    break
                if command or db.scalar(select(m.Event.id).where(m.Event.account_id == acct.id, m.Event.source_key == skip_key)):
                    continue
                ref = expiry.intent.position_step
                entry = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
                    m.Command.version == plan.approved_version, m.Command.step_id == ref)) if ref else None
                target = expiry.intent.ticket or ((entry.result or {}).get("order") or {}).get("ticket") if entry else expiry.intent.ticket
                live = next((o for o in acct.snapshot["orders"] if o["ticket"] == target), None)
                if (entry is None and ref) or (entry and entry.state in {"rejected", "expired"}) or (live and live["status"] != "pending"):
                    event(db, acct, "expiry_cancel_skipped", {"step_id": expiry.id,
                          "reason": "entry_not_pending", "existing_position_unchanged": True}, plan_id=plan.id, key=skip_key)
                    continue
                pending_expiry.append(expiry)
            if failed_expiry:
                continue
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
            current = None
            if step.condition.kind in {"cross_above", "cross_below"}:
                key = (plan.id, plan.approved_version, step.id)
                row = db.get(m.ConditionState, key)
                try:
                    if step.condition.dynamic:
                        from .inputs import composite_sample
                        current = composite_sample(db, step.condition.dynamic, row.evidence if row else None, at=now_ms())
                    else:
                        quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
                        if not quote or not 0 <= now_ms() - quote["observed_at"] <= 15_000:
                            continue
                        price = quote["bid"]
                        if step.condition.source == "mt4_r_v1":
                            entry = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
                                m.Command.version == plan.approved_version, m.Command.step_id == step.intent.position_step,
                                m.Command.state == "succeeded"))
                            if not entry or not (entry.result or {}).get("order"):
                                continue
                            original = entry.result["order"]
                            risk = abs(Decimal(original["open_price"]) - Decimal(original["sl"]))
                            if risk <= 0:
                                fail("ORIGINAL_R_UNKNOWN", "Original protected risk is not positive")
                            sign = 1 if original["order_type"].startswith("buy") else -1
                            exit_price = quote["bid"] if sign == 1 else quote["ask"]
                            price = str(sign * (Decimal(exit_price) - Decimal(original["open_price"])) / risk)
                        current = {"price": price, "threshold": step.condition.threshold,
                                   "threshold_version": f"{plan.approved_version}:{step.condition.threshold}",
                                   "observed_at": quote["observed_at"], "source": step.condition.source}
                except (CapabilityError, ValueError) as error:
                    # Discard crossing baseline across unavailable or unknown sessions.
                    unavailable = {"unavailable_at": now_ms(), "reason": str(error)}
                    if row and row.evidence.get("frozen_atr"):
                        unavailable["frozen_atr"] = row.evidence["frozen_atr"]
                    if row:
                        row.evidence = unavailable
                    else:
                        db.add(m.ConditionState(plan_id=plan.id, version=plan.approved_version,
                                                step_id=step.id, evidence=unavailable))
                    continue
                previous = row.evidence if row and "price" in row.evidence else None
                fired = crossing(previous, current, step.condition.kind)
                if row:
                    row.evidence = current
                else:
                    db.add(m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id, evidence=current))
                if not fired:
                    continue
            try:
                command = submit_command(db, acct, SubmitCommand(account_id=acct.id, plan_id=plan.id,
                    version=plan.approved_version, step_id=step.id,
                    idempotency_key=f"auto:{plan.id}:{plan.approved_version}:{step.id}"), triggered=True, trigger_evidence=current)
                event(db, acct, "management_triggered", {"step_id": step.id}, plan_id=plan.id, command_id=command["id"])
                return
            except CapabilityError as error:
                if error.code in {"DEPENDENCY_PENDING", "ENTRIES_PAUSED"}:
                    continue
                plan.state = "stopped"
                event(db, acct, "management_blocked", error.result(), plan_id=plan.id)
                break
