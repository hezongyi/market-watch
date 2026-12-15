"""Only verified fills and explicit remainder evidence may extend the ticket chain."""
from decimal import Decimal

from sqlalchemy import select

from . import models as m


def link(db, cmd, pos, order, previous=None):
    db.add(m.PositionOrder(account_id=cmd.account_id, position_id=pos.id, command_id=cmd.id,
        ticket=order["ticket"], previous_ticket=previous, symbol=order["symbol"],
        opened=order.get("open_time") or pos.anchor.get("open_time") or pos.anchor["broker_time"],
        facts={"order": order, "action": cmd.payload["action"], "remaining_lots": pos.remaining_lots}))


def fill(db, cmd, order):
    if cmd.payload["action"] != "open" or order["status"] != "position":
        return
    if db.scalar(select(m.Position.id).where(m.Position.account_id == cmd.account_id,
                                             m.Position.origin_key == cmd.id)):
        return
    group = m.TradingGroup(account_id=cmd.account_id, symbol=order["symbol"], direction=order["order_type"])
    db.add(group)
    db.flush()
    pos = m.Position(account_id=cmd.account_id, source_plan_id=cmd.plan_id, group_id=group.id,
                     origin_key=cmd.id, anchor=order, ticket=order["ticket"], remaining_lots=order["lots"])
    db.add(pos)
    db.flush()
    db.add(m.Assignment(account_id=cmd.account_id, position_id=pos.id, plan_id=cmd.plan_id, version=cmd.version,
                        generation=1, started_at=cmd.updated_at))
    link(db, cmd, pos, order)
    db.flush()


def confirmed(db, cmd):
    result = cmd.result
    order = result["order"]
    if cmd.payload["action"] == "open":
        fill(db, cmd, order)
        return
    if cmd.payload["action"] != "close":
        return
    rows = list(db.scalars(select(m.Position).where(m.Position.account_id == cmd.account_id,
        m.Position.ticket == cmd.payload["ticket"], m.Position.status == "open")))
    if len(rows) != 1:
        return
    pos = rows[0]
    remainder = result.get("remaining_order")
    left = Decimal(pos.remaining_lots) - Decimal(cmd.payload["lots"])
    # A same-ticket MT4 partial close reports the selected live remainder in
    # both order fields. A replacement-ticket recovery reports the closed leg.
    live_remainder = (remainder and order == remainder and result.get("closed_lots")
                      and remainder.get("ticket") == pos.ticket and order["status"] == "position")
    if (order["ticket"] != pos.ticket or order["symbol"] != pos.anchor["symbol"]
            or order["order_type"] != pos.anchor["order_type"] or (order["status"] != "closed" and not live_remainder)
            or Decimal(order["open_price"]) != Decimal(pos.anchor["open_price"])
            or Decimal(result.get("closed_lots", order["lots"])) != Decimal(cmd.payload["lots"])
            or left < 0 or bool(left) != bool(remainder)
            or (remainder and (remainder.get("ticket") != result.get("remaining_ticket")
                or remainder.get("symbol") != order["symbol"] or remainder.get("order_type") != order["order_type"]
                or remainder.get("status") != "position" or Decimal(remainder["lots"]) != left
                or Decimal(remainder["open_price"]) != Decimal(pos.anchor["open_price"])))):
        pos.status = "needs_review"
        return
    previous = pos.ticket
    pos.remaining_lots = format(left, "f")
    if remainder:
        pos.ticket = remainder["ticket"]
    else:
        pos.status = "closed"
        for grant in db.scalars(select(m.Assignment).where(m.Assignment.account_id == cmd.account_id,
                m.Assignment.position_id == pos.id, m.Assignment.ended_at.is_(None))):
            grant.ended_at = cmd.updated_at
    link(db, cmd, pos, remainder or order, previous)


def finish_flat(db, acct, plan):
    """A disappeared ticket alone is never proof of a full exit."""
    from .service import event

    if acct.snapshot.get("reconcile_next_snapshot"):
        return False
    positions = list(db.scalars(select(m.Position).join(m.Assignment,
        (m.Assignment.account_id == m.Position.account_id) & (m.Assignment.position_id == m.Position.id))
        .where(m.Assignment.account_id == acct.id, m.Assignment.plan_id == plan.id,
               m.Assignment.version == plan.approved_version)))
    if not positions or any(p.status != "closed" or Decimal(p.remaining_lots) != 0 for p in positions):
        return False
    if any(o["ticket"] in {p.ticket for p in positions} for o in acct.snapshot.get("orders", [])):
        return False
    plan.state = "completed"
    event(db, acct, "plan_completed", {"reason": "verified_flat", "positions": [p.id for p in positions]},
          plan_id=plan.id, key=f"flat:{plan.id}:{plan.approved_version}")
    return True
