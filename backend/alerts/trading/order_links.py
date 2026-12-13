"""Persist explicit plan-to-broker-order evidence without fuzzy history matching."""

from sqlalchemy import select

from . import models as m
from .archive import stamp
from .domain import digest

_ORDER_CONTAINERS = {"order", "remaining_order", "anchor", "position", "trade"}
_BROKER_ORDER_EVENTS = {
    "broker_entry_filled",
    "broker_order_cancelled", "broker_partial_exit", "broker_exit_observed",
    "broker_ticket_closed", "protection_changed",
}


def _order_objects(value):
    if isinstance(value, dict):
        if value.get("ticket") and value.get("symbol"):
            yield value
        for key, child in value.items():
            if key in _ORDER_CONTAINERS or key == "result":
                yield from _order_objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from _order_objects(child)


def _opened(order):
    opened = order.get("open_time") or order.get("opened")
    if not opened and order.get("status") in {"pending", "position"}:
        opened = order.get("broker_time")
    return stamp(opened)


def _resolve(db, acct, ticket, symbol):
    candidates = []
    for collection in (acct.snapshot.get("orders", []), acct.snapshot.get("history", [])):
        candidates.extend(order for order in collection
                          if str(order.get("ticket")) == str(ticket) and order.get("symbol") == symbol)
    candidates.extend(db.scalars(select(m.ArchiveOrder).where(
        m.ArchiveOrder.account_id == acct.id, m.ArchiveOrder.ticket == str(ticket),
        m.ArchiveOrder.symbol == symbol)))
    opened = {value for order in candidates if (value := _opened(order if isinstance(order, dict) else order.facts | {
        "ticket": order.ticket, "symbol": order.symbol, "opened": order.opened,
    }))}
    if len(opened) == 1:
        value = next(iter(opened))
        order = next((item for item in candidates if _opened(item if isinstance(item, dict) else {
            **item.facts, "ticket": item.ticket, "symbol": item.symbol, "opened": item.opened,
        }) == value), None)
        if order is not None:
            return order if isinstance(order, dict) else {
                **order.facts, "ticket": order.ticket, "symbol": order.symbol,
                "opened": order.opened, "order_type": order.facts.get("side"),
            }
    return {"ticket": str(ticket), "symbol": symbol, "opened": None}


def record_reference(db, acct, plan_id, step_id, order, *, relation, evidence_kind, evidence_id):
    ticket, symbol = order.get("ticket"), order.get("symbol")
    if not ticket or not symbol:
        return None
    opened = _opened(order)
    identity = [acct.id, plan_id, step_id, str(ticket), symbol, opened, relation, evidence_kind, evidence_id]
    ident = digest(identity)
    if db.get(m.PlanOrderReference, ident):
        return None
    row = m.PlanOrderReference(
        id=ident, account_id=acct.id, plan_id=plan_id, step_id=step_id,
        ticket=str(ticket), symbol=symbol, order_type=order.get("order_type") or order.get("side"),
        opened=opened, relation=relation, evidence_kind=evidence_kind,
        evidence_id=str(evidence_id),
    )
    db.add(row)
    return row


def record_event(db, acct, *, event_id, kind, payload, plan_id, command_id):
    if not plan_id:
        return
    command = db.get(m.Command, command_id) if command_id else None
    step_id = payload.get("step_id") or (command.step_id if command else None)
    linked = set()

    def add(order, relation):
        key = (str(order.get("ticket")), order.get("symbol"), _opened(order))
        if key in linked:
            return
        linked.add(key)
        record_reference(db, acct, plan_id, step_id, order, relation=relation,
                         evidence_kind=kind, evidence_id=event_id)

    # A plan's successful open command establishes origin. A filled event is
    # equivalent evidence for a pending entry. Unknown receipts never establish it.
    if command:
        action = (command.payload or {}).get("action")
        if action == "open":
            if kind in {"command_succeeded", "broker_entry_filled"}:
                for order in _order_objects(payload):
                    add(order, "opened_by_plan")
        else:
            ticket = (command.payload or {}).get("ticket")
            symbol = (command.payload or {}).get("symbol")
            if ticket and symbol:
                add(_resolve(db, acct, ticket, symbol), "referenced_by_plan")

    # Reconciliation and management events carry broker facts directly. They are
    # retained as plan relations, while their provenance remains visible to readers.
    # Bridge receipts are append-only evidence, including unknown and late
    # contradictory results. Only terminal command_succeeded events above and
    # broker reconciliation events below establish an order relationship.
    if kind in _BROKER_ORDER_EVENTS:
        for order in _order_objects(payload):
            relation = "opened_by_plan" if kind == "broker_entry_filled" else "managed_by_plan"
            add(order, relation)


def record_attachment(db, acct, plan, spec, *, evidence_id):
    attached = spec.get("attached")
    if not attached:
        return
    order = next((item for item in acct.snapshot.get("orders", [])
                  if str(item.get("ticket")) == str(attached.get("ticket"))
                  and item.get("symbol") == attached.get("symbol")), None)
    if order:
        record_reference(db, acct, plan.id, "holding", order, relation="managed_by_plan",
                         evidence_kind="plan_attachment", evidence_id=evidence_id)
