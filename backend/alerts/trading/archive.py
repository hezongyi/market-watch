"""Account-scoped broker archive. Native timestamps stay in the broker clock."""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from . import models as m
from .domain import digest


def number(value):
    if value is None or value == "":
        return None
    amount = Decimal(str(value).replace(" ", ""))
    if not amount.is_finite():
        raise ValueError("Non-finite archive value")
    return format(amount.normalize(), "f")


def stamp(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).strip().replace(".", "-")).isoformat(
            sep=" ", timespec="seconds"
        )
    except ValueError:
        return None


def family(kind):
    if kind in ("ended_pending", "cancelled"):
        return "ended_pending"
    return kind


def natural_key(account, facts):
    kind = family(facts["kind"])
    key = [account, facts["ticket"], kind, facts.get("symbol", ""), facts.get("side")]
    if kind in ("position", "pending"):
        key += [facts.get("opened"), facts.get("open_price")]
    if kind == "closed":
        key += [facts.get(k) for k in ("ended", "lots", "open_price", "close_price")]
    return digest(key)


class Writer:
    """Caller locks account before creating this writer; imports never overwrite snapshots."""

    def __init__(self, db, account, tickets=None):
        self.db = db
        self.account = account
        query = select(m.ArchiveOrder).where(m.ArchiveOrder.account_id == account)
        if tickets is not None:
            query = query.where(m.ArchiveOrder.ticket.in_(tickets))
        self.rows = {row.id: row for row in db.scalars(query)}
        self.tickets = defaultdict(list)
        for row in self.rows.values():
            self.tickets[row.ticket].append(row)

    def add(self, source, locator, facts, *, evidence_id=None):
        key = natural_key(self.account, facts)
        row = self.rows.get(key)
        # A workbook can contain several realizations at the same price/time.
        # Keep a different recorded PL as a separate observation, not an overwrite.
        if (
            row
            and facts["kind"] == "closed"
            and facts.get("profit") is not None
            and row.facts.get("profit") not in (None, facts["profit"])
        ):
            key = digest([key, facts["profit"]])
            row = self.rows.get(key)
        if not row:
            row = m.ArchiveOrder(
                id=key,
                account_id=self.account,
                ticket=facts["ticket"],
                kind=facts["kind"],
                symbol=facts.get("symbol", ""),
                facts={},
            )
            self.rows[key] = row
            self.tickets[row.ticket].append(row)
            self.db.add(row)
        old = row.facts
        combined = dict(old)
        for field, value in facts.items():
            if value is not None and (source != "workbook" or combined.get(field) is None):
                combined[field] = value
        if old.get("kind") == "cancelled":
            combined["kind"] = "cancelled"
        if source == "workbook":
            combined["workbook_pl"] = facts["profit"]
        sources = sorted(set(old.get("sources", [])) | {source})
        combined["sources"] = sources
        if combined["kind"] == "closed" and "bridge" in sources:
            fields = ["profit", "commission", "swap"]
            if "statement" in sources:
                fields.append("tax")
            combined["missing_fields"] = [k for k in fields if combined.get(k) is None]
        if source == "bridge" and old.get("opened") and not combined.get("opened"):
            combined["opened"] = old["opened"]
        if not combined.get("opened") and facts["kind"] in ("closed", "ended_pending", "cancelled"):
            prior = [
                x
                for x in self.tickets[row.ticket]
                if x.kind in ("position", "pending") and x.symbol == row.symbol
            ]
            if len(prior) == 1:
                combined["opened"] = prior[0].opened
        row.opened, row.ended = combined.get("opened"), combined.get("ended")
        row.kind = combined["kind"]
        if old != combined:
            row.facts = combined
        ev = evidence_id or digest([key, source, locator, facts])
        return row, m.ArchiveEvidence(
            id=ev, order_id=key, source=source, locator=locator, facts=facts
        )


def broker_fact(order):
    kind = order["status"]
    historical = kind in ("closed", "cancelled")
    fact = dict(
        ticket=order["ticket"],
        symbol=order["symbol"].upper(),
        side=order["order_type"],
        kind=kind,
        opened=stamp(order.get("open_time") or (None if historical else order["broker_time"])),
        ended=stamp(order.get("close_time") or (order["broker_time"] if historical else None)),
        unit="lots",
    )
    for field in ("lots", "open_price", "close_price", "sl", "tp", "profit", "swap", "commission"):
        if historical or field not in ("profit", "swap", "commission"):
            fact[field] = number(order.get(field))
    return fact


def capture(db, acct, incoming, previous):
    """Only changed structural facts reach storage. Missing tickets stay archived."""
    if not incoming.get("broker_online") or not incoming.get("complete"):
        return
    updates = []
    for name in ("orders", "history", "cash_operations"):
        items = incoming.get(name) or []
        before = previous.get(name) or []
        if items == before:
            continue

        def fact(o):
            if name == "cash_operations":
                dt = datetime.fromtimestamp(o["broker_time"], timezone.utc).replace(tzinfo=None)
                return dict(
                    ticket=o["ticket"], kind="cash", amount=number(o["amount"]), ended=stamp(dt)
                )
            return broker_fact(o)

        prior = {digest(fact(o)) for o in before}
        for item in items:
            normalized = fact(item)
            if digest(normalized) not in prior:
                updates.append(normalized)
    if not updates:
        return
    writer = Writer(db, acct.id, {o["ticket"] for o in updates})
    evidence = []
    closed = {}
    from .replay_clock import observed_clock
    for facts in updates:
        row, ev = writer.add("bridge", str(incoming["captured_at"]), facts)
        if row.kind in ("position", "closed"):
            clock = {}
            if row.kind == "closed":
                positions = [other for other in writer.tickets[row.ticket]
                             if other.kind == "position" and other.symbol == row.symbol
                             and row.opened and other.opened == row.opened
                             and other.facts.get("side") == row.facts.get("side")
                             and row.facts.get("open_price")
                             and other.facts.get("open_price") == row.facts["open_price"]]
                if len(positions) == 1:
                    clock.update(positions[0].facts.get("replay_clock", {}))
            clock.update(observed_clock(incoming, facts))
            clock.update(row.facts.get("replay_clock", {}))
            if clock:
                row.facts = {**row.facts, "replay_clock": clock}
        evidence.append(ev)
        if row.kind == "closed":
            closed[row.id] = row
    db.flush()
    if closed:
        from .positions import link_archive
        link_archive(db, acct, closed)
    existing = set(
        db.scalars(
            select(m.ArchiveEvidence.id).where(m.ArchiveEvidence.id.in_([e.id for e in evidence]))
        )
    )
    for ev in evidence:
        if ev.id not in existing:
            db.add(ev)
            existing.add(ev.id)
