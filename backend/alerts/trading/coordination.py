"""Deterministic ordering of commands already admitted by their respective rules."""

from decimal import Decimal

from sqlalchemy import select

from . import models as m


def priority(cmd, orders):
    action = cmd.payload["action"]
    order = orders.get(cmd.payload.get("ticket"), {})
    if action == "cancel":
        tier = 0
    elif action == "close":
        lots = cmd.payload.get("lots")
        tier = (
            1
            if cmd.payload.get("close_remaining")
            or (lots and order.get("lots") and Decimal(lots) == Decimal(order["lots"]))
            else 3
        )
    elif action == "modify" and cmd.payload.get("price") is None:
        tier = 2 if cmd.payload.get("sl") and cmd.payload.get("sl") != order.get("sl") else 4
    else:
        tier = 5 if cmd.step_id.startswith("si_") else 6
    return tier, cmd.updated_at, cmd.id


def next_command(db, acct):
    rows = db.scalars(
        select(m.Command).where(m.Command.account_id == acct.id, m.Command.state == "accepted")
    )
    orders = {o["ticket"]: o for o in acct.snapshot.get("orders", [])}
    return min(rows, key=lambda item: priority(item, orders), default=None)


def pending_risk(db, acct, plan):
    """Cross-version obligations still outlive the last confirmed closing fill."""
    from .domain import ACTIVE

    if db.scalar(
        select(m.Command.id)
        .where(m.Command.plan_id == plan.id, m.Command.state.in_(ACTIVE))
        .limit(1)
    ):
        return True
    pending = {o["ticket"] for o in acct.snapshot.get("orders", []) if o.get("status") == "pending"}
    return bool(
        pending
        and any(
            ((cmd.result or {}).get("order") or {}).get("ticket") in pending
            for cmd in db.scalars(
                select(m.Command).where(
                    m.Command.plan_id == plan.id, m.Command.state == "succeeded"
                )
            )
        )
    )
