"""Resolve logical holdings through verified fills, assignments and broker remainder chains."""

from decimal import Decimal

from sqlalchemy import select

from . import models as m
from .domain import fail, order_hash
from .exits import fractional_lots
from .order_target import entry_command


def position_origin(db, acct, plan_id, version, step_id, *, filled=True):
    state = db.get(m.ConditionState, (plan_id, version, step_id))
    if state and state.evidence.get("anchor"):
        return state.evidence["anchor"]
    entry = entry_command(db, plan_id, version, step_id)
    if not entry or entry.state != "succeeded" or not (entry.result or {}).get("order"):
        fail("DEPENDENCY_PENDING", "Original entry has no confirmed broker quantity")
    return filled_order(db, acct, entry) if filled else entry.result["order"]


def remaining_position(db, plan_id, version, original, *, single_entry=False):
    ticket, expected_lots = original["ticket"], Decimal(original["lots"])
    # Walk only explicit broker-confirmed relationships. Never infer from comments.
    revision = db.get(m.Revision, (plan_id, version))
    version_filter = m.Command.version == version
    if revision and revision.spec.get("schema_version") == 2:
        version_filter = m.Command.version <= version
    related = list(
        db.scalars(
            select(m.Command)
            .where(m.Command.plan_id == plan_id, version_filter, m.Command.state == "succeeded")
            .order_by(m.Command.updated_at, m.Command.id)
        )
    )
    consumed = set()
    while True:
        # MT4 may retain the ticket after several partial closes. Follow each
        # receipt once, using the confirmed remainder quantity to order a chain
        # even when two receipt timestamps have the same millisecond.
        candidates = [
            c
            for c in related
            if c.id not in consumed
            and c.payload["action"] == "close"
            and c.payload.get("ticket") == ticket
        ]
        close = next(
            (
                c
                for c in candidates
                if Decimal((c.result or {}).get("closed_lots", c.payload["lots"])) == expected_lots
                or (
                    (c.result or {}).get("remaining_order")
                    and Decimal(c.result["remaining_order"]["lots"])
                    == expected_lots - Decimal(c.result.get("closed_lots", c.payload["lots"]))
                )
            ),
            None,
        )
        if not close:
            if candidates:
                fail(
                    "TICKET_RELATION_UNKNOWN",
                    "Close receipts do not form a verified quantity chain",
                )
            break
        consumed.add(close.id)
        result = close.result or {}
        expected_lots -= Decimal(result.get("closed_lots", close.payload["lots"]))
        if expected_lots <= 0:
            fail("POSITION_CLOSED", "Original position has been fully consumed")
        if not result.get("remaining_ticket") or not result.get("remaining_order"):
            fail(
                "TICKET_RELATION_UNKNOWN",
                "Partial-close remainder requires broker-confirmed linkage",
            )
        ticket = result["remaining_ticket"]
        remainder = result["remaining_order"]
        if (
            ticket != remainder["ticket"]
            or remainder["symbol"] != original["symbol"]
            or remainder["order_type"] != original["order_type"].split("_")[0]
            or Decimal(remainder["lots"]) != expected_lots
        ):
            fail("TICKET_RELATION_UNKNOWN", "Inconsistent broker-confirmed remainder")
    if single_entry and any(
        c.payload["action"] == "close" and c.id not in consumed for c in related
    ):
        fail("TICKET_RELATION_UNKNOWN", "Unlinked close receipt in the original position chain")
    return ticket, expected_lots, related


def resolve_position(db, acct, plan_id, version, intent):
    payload = intent.model_dump(mode="json", exclude_unset=True)
    if not intent.position_step:
        return payload
    if acct.snapshot.get("reconcile_next_snapshot"):
        fail("DEPENDENCY_PENDING", "等待券商快照核对上一笔指令")
    original = position_origin(db, acct, plan_id, version, intent.position_step, filled=False)
    state = db.get(m.ConditionState, (plan_id, version, intent.position_step))
    if state and (state.evidence.get("handoff_id") or state.evidence.get("position_id")):
        from .handoff import verified_order
        from .revisions import owner

        pos = db.get(m.Position, state.evidence["position_id"])
        grant = owner(db, acct, pos.id)
        if not grant or grant.plan_id != plan_id or grant.version != version:
            fail("MANAGEMENT_CONFLICT", "管理权已转交")
        baseline = verified_order(db, acct, pos)
        ticket, expected_lots, related = pos.ticket, Decimal(pos.remaining_lots), []
    else:
        baseline = original
        ticket, expected_lots, related = remaining_position(db, plan_id, version, original)
    order = next((o for o in acct.snapshot.get("orders", []) if o["ticket"] == ticket), None)
    statuses = (
        {"pending"}
        if intent.action == "cancel"
        else ({"pending", "position"} if intent.action == "modify" else {"position"})
    )
    if not order:
        from .reconciliation import broker_review

        facts = broker_review(acct, related)
        if ticket not in facts["unmatched_tickets"] and any(
            o["ticket"] == ticket for o in facts["history"]
        ):
            fail("POSITION_CLOSED", "Broker history confirms the original position is closed")
    if not order or order["status"] not in statuses:
        fail("DEPENDENCY_PENDING", "Entry has not filled or its live position is not synchronized")
    if Decimal(order["lots"]) != expected_lots:
        if acct.snapshot.get("reconcile_next_snapshot"):
            fail("DEPENDENCY_PENDING", "Waiting for broker snapshot after receipt")
        fail(
            "MANUAL_POSITION_CONFLICT",
            "Manual position change conflicts with original shares; no replacement entry",
        )
    expected = baseline
    for cmd in related:
        if (
            cmd.payload.get("ticket") == ticket
            and cmd.payload["action"] == "modify"
            and (cmd.result or {}).get("order")
        ):
            expected = cmd.result["order"]
        if (cmd.result or {}).get("remaining_ticket") == ticket:
            expected = cmd.result["remaining_order"]
    if expected["status"] == "pending" and order["status"] == "position":
        from .reconciliation import matches

        entry = entry_command(db, plan_id, version, intent.position_step)
        if not entry or not matches(original, order, command_id=entry.id):
            fail("DEPENDENCY_PENDING", "挂单成交缺少原指令的券商标记，等待核对")
    if order["symbol"] != original["symbol"] or order["order_type"] not in {
        original["order_type"],
        original["order_type"].split("_")[0],
    }:
        fail("MANUAL_POSITION_CONFLICT", "Position identity changed")
    if order["order_type"] == expected["order_type"] and (
        order.get("open_time") or order["broker_time"]
    ) != (expected.get("open_time") or expected["broker_time"]):
        fail("MANUAL_POSITION_CONFLICT", "Ticket opening identity changed")
    if any(Decimal(order[k]) != Decimal(expected[k]) for k in ("sl", "tp")):
        if acct.snapshot.get("reconcile_next_snapshot"):
            fail("DEPENDENCY_PENDING", "Waiting for broker snapshot after receipt")
        fail(
            "MANUAL_POSITION_CONFLICT", "Protection changed outside this approved management chain"
        )
    if (
        intent.action == "modify"
        and intent.tp is not None
        and intent.sl is None
        and intent.price is None
        and Decimal(intent.tp) == Decimal(order["tp"])
    ):
        fail("ALREADY_PROTECTED", "券商止盈已与目标一致")
    if intent.sl_policy == "entry_break_even_v1":
        payload["sl"] = position_origin(db, acct, plan_id, version, intent.position_step)[
            "open_price"
        ]
    if intent.sl_policy == "entry_break_even_v1" or (
        intent.action == "modify"
        and intent.sl is not None
        and db.get(m.Revision, (plan_id, version)).spec.get("schema_version") == 2
    ):
        direction = 1 if order["order_type"] == "buy" else -1
        if (
            Decimal(order["sl"]) > 0
            and direction * (Decimal(payload["sl"]) - Decimal(order["sl"])) <= 0
        ):
            fail("ALREADY_PROTECTED", "已有止损优于或等于目标保护价")
    payload.pop("sl_policy", None)
    payload.pop("position_step", None)
    fraction = payload.pop("original_fraction", None)
    remaining = payload.pop("close_remaining", False)
    payload.pop("small_share_policy", None)
    payload.update(ticket=ticket, expected_order_hash=order_hash(order))
    if remaining:
        payload["lots"] = order["lots"]
    elif fraction is not None:
        rule = next(r for r in acct.snapshot["instruments"] if r["symbol"] == intent.symbol)
        payload["lots"] = str(
            fractional_lots(Decimal(original["lots"]), expected_lots, intent, rule)
        )
    return payload


def filled_order(db, acct, entry):
    order = entry.result["order"]
    if order["status"] == "position":
        return order
    fact = db.scalar(
        select(m.Event).where(
            m.Event.account_id == acct.id, m.Event.source_key == "fill:" + entry.id
        )
    )
    if not fact:
        fail("DEPENDENCY_PENDING", "Pending entry has no confirmed fill")
    return fact.payload["order"]
