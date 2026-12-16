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
    run = db.scalar(select(m.RuleRun).where(m.RuleRun.account_id == cmd.account_id,m.RuleRun.command_id == cmd.id))
    if run and run.position_id:
        group = db.get(m.TradingGroup,run.target_id)
        group.adds += 1
        db.add(m.ConditionState(plan_id=cmd.plan_id,version=cmd.version,step_id=cmd.step_id,
            evidence=dict(consumed=True,confirmed=True,filled=True,anchor=order,command_id=cmd.id,
                          ticket=order["ticket"],handoff_id=cmd.id)))
    else:
        group = m.TradingGroup(account_id=cmd.account_id, symbol=order["symbol"], direction=order["order_type"])
        db.add(group)
    db.flush()
    pos = m.Position(account_id=cmd.account_id, source_plan_id=cmd.plan_id, group_id=group.id,
                     origin_key=cmd.id, anchor=order, ticket=order["ticket"], remaining_lots=order["lots"])
    db.add(pos)
    db.flush()
    if run and run.position_id:
        state = db.get(m.ConditionState,(cmd.plan_id,cmd.version,cmd.step_id))
        state.evidence = {**state.evidence,"position_id":pos.id}
    db.add(m.Assignment(account_id=cmd.account_id, position_id=pos.id, plan_id=cmd.plan_id, version=cmd.version,
                        generation=1, started_at=cmd.updated_at))
    if run and not run.position_id:
        revision=db.get(m.Revision,(cmd.plan_id,cmd.version))
        if revision.spec.get("group_budget_usd") and revision.spec.get("max_adds"):
            group.budget=dict(max_adds=revision.spec["max_adds"],group_budget_usd=revision.spec["group_budget_usd"])
        db.add(m.ConditionState(plan_id=cmd.plan_id,version=cmd.version,step_id=cmd.step_id,
            evidence=dict(consumed=True,confirmed=True,filled=True,anchor=order,command_id=cmd.id,
                          position_id=pos.id,ticket=pos.ticket)))
    link(db, cmd, pos, order)
    db.flush()
    if run and not run.position_id:
        run.position_id=pos.id
        run.generation=1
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
    moved = {c.evidence["position_id"] for c in db.scalars(select(m.ConditionState).where(
        m.ConditionState.plan_id == plan.id, m.ConditionState.version == plan.approved_version))
        if c.evidence.get("transferred_to") and c.evidence.get("position_id")}
    positions = [p for p in positions if p.id not in moved]
    if not positions or any(p.status != "closed" or Decimal(p.remaining_lots) != 0 for p in positions):
        return False
    if any(o["ticket"] in {p.ticket for p in positions} for o in acct.snapshot.get("orders", [])):
        return False
    plan.state = "completed"
    event(db, acct, "plan_completed", {"reason": "verified_flat", "positions": [p.id for p in positions]},
          plan_id=plan.id, key=f"flat:{plan.id}:{plan.approved_version}")
    return True


def identity_index(db, acct):
    """One account, one batch of evidence. Ambiguous keys remain unresolved."""
    from collections import defaultdict

    from .archive import stamp

    positions = {p.id: p for p in db.scalars(select(m.Position).where(m.Position.account_id == acct.id))}
    identities = defaultdict(set)
    grants = defaultdict(list)
    tickets = defaultdict(list)
    if positions:
        for leg in db.scalars(select(m.PositionOrder).where(m.PositionOrder.account_id == acct.id,
                m.PositionOrder.archive_id.is_(None))):
            order = leg.facts.get("order") or {}
            opening = stamp(leg.opened)
            if opening and order.get("open_price") and order.get("order_type"):
                key = (leg.ticket, leg.symbol, opening, order["order_type"], Decimal(order["open_price"]))
                identities[key].add(leg.position_id)
            if not leg.archive_id:
                tickets[leg.position_id].append(leg)
        for pid, legs in tickets.items():
            legs.sort(key=lambda leg: (-Decimal(leg.facts.get("remaining_lots", positions[pid].anchor["lots"])), leg.id))
        for grant in db.scalars(select(m.Assignment).where(m.Assignment.account_id == acct.id)
                                .order_by(m.Assignment.generation)):
            grants[grant.position_id].append(grant)
    return positions, identities, grants, tickets


def match_archive(index, row):
    positions, identities, _, _ = index
    facts = row.facts
    if not row.opened or not facts.get("open_price") or not facts.get("lots"):
        return None
    ids = identities.get((row.ticket, row.symbol, row.opened, facts.get("side"), Decimal(facts["open_price"])), ())
    if len(ids) != 1:
        return None
    pos = positions[next(iter(ids))]
    if not 0 < Decimal(facts["lots"]) <= Decimal(pos.anchor["lots"]):
        return None
    return pos


def describe(index, pos):
    grants = index[2][pos.id]
    active = next((g for g in grants if g.ended_at is None), None)
    anchor = pos.anchor
    stop = anchor.get("risk_sl", anchor["sl"])
    risk = (Decimal(anchor["open_price"]) - Decimal(stop or anchor["open_price"])) * (1 if anchor["order_type"] == "buy" else -1)
    return dict(position_id=pos.id, group_id=pos.group_id, ticket=pos.ticket, symbol=anchor["symbol"],
                direction=anchor["order_type"], source_plan_id=pos.source_plan_id,
                manager_plan_id=active.plan_id if active else None, generation=active.generation if active else None,
                managed_version=active.version if active else None, status=pos.status,
                original_lots=anchor["lots"], remaining_lots=pos.remaining_lots,
                entry=anchor["open_price"], initial_sl=stop,
                risk_basis=anchor.get("risk_basis", "entry" if pos.source_plan_id else "adoption"),
                lots_basis=anchor.get("lots_basis", "entry" if pos.source_plan_id else "adoption"),
                original_r=format(risk, "f") if risk > 0 else None,
                assignments=[dict(plan_id=g.plan_id, version=g.version, generation=g.generation,
                                  started_at=g.started_at, ended_at=g.ended_at) for g in grants],
                tickets=[dict(ticket=leg.ticket, previous_ticket=leg.previous_ticket,
                              command_id=leg.command_id, opened=leg.opened)
                         for leg in index[3][pos.id]])


def list_positions(db, acct, q):
    index = identity_index(db, acct)
    items = []
    for p in index[0].values():
        if q.plan_id and not any(g.plan_id == q.plan_id for g in index[2][p.id]):
            continue
        if q.symbol and p.anchor["symbol"] != q.symbol.upper():
            continue
        if q.direction and p.anchor["order_type"] != q.direction:
            continue
        item = describe(index, p)
        if q.available is not None and (not item["manager_plan_id"] and p.status == "open") != q.available:
            continue
        items.append(item)
    if q.available is True and not q.plan_id and acct.identity["environment"] != "archived":
        from ..storage import now_ms
        from .domain import blockers, order_hash

        occupied = {p.ticket for p in index[0].values() if p.status != "closed"}
        if not blockers(acct, now_ms()) and not acct.snapshot.get("reconcile_next_snapshot"):
            for order in acct.snapshot.get("orders", []):
                if (order["ticket"] in occupied or order["status"] != "position" or Decimal(order["sl"]) <= 0
                        or (q.symbol and order["symbol"] != q.symbol.upper())
                        or (q.direction and order["order_type"] != q.direction)):
                    continue
                items.append(dict(position_id=None, status="external", ticket=order["ticket"],
                    symbol=order["symbol"], direction=order["order_type"], remaining_lots=order["lots"],
                    entry=order["open_price"], sl=order["sl"], tp=order["tp"], expected_order_hash=order_hash(order)))
    items.sort(key=lambda x: (x["status"] != "open", x["position_id"] or x["ticket"]))
    end = q.cursor + q.limit
    return dict(items=items[q.cursor:end], total=len(items), next_cursor=end if len(items) > end else None)


def realized(rows):
    from .archive_query import net

    unique = {row.id: row for row in rows}
    amounts = [net(row) for row in unique.values()]
    complete = all(value is not None and not raw for value, raw in amounts)
    return {"net": format(sum((value for value, _ in amounts), Decimal(0)), ".10f") if complete else None,
            "net_complete": complete, "realized_count": len(unique)}


def get_group(db, acct, q):
    from .domain import fail

    group = db.get(m.TradingGroup, q.group_id)
    if not group or group.account_id != acct.id:
        fail("NOT_FOUND", "未知交易组")
    index = identity_index(db, acct)
    members = [p for p in index[0].values() if p.group_id == group.id]
    orders = db.scalars(select(m.ArchiveOrder).where(m.ArchiveOrder.account_id == acct.id,
        m.ArchiveOrder.kind == "closed", m.ArchiveOrder.symbol == group.symbol))
    facts = [o for o in orders if (p := match_archive(index, o)) and p.group_id == group.id]
    expected = sum((Decimal(p.anchor["lots"]) - Decimal(p.remaining_lots) for p in members), Decimal(0))
    covered = sum((Decimal(row.facts["lots"]) for row in facts), Decimal(0))
    return dict(group_id=group.id, symbol=group.symbol, direction=group.direction, budget=group.budget,
                adds=group.adds, items=[describe(index, p) for p in members],
                archive_ids=[row.id for row in facts], quantity_complete=expected == covered, **realized(facts))


def current_openings(db, acct, members):
    """A replacement ticket can have a different broker opening time."""
    changed = {p.id:p for p in members if p.ticket != p.anchor["ticket"]}
    openings = {}
    if changed:
        for leg in db.scalars(select(m.PositionOrder).where(m.PositionOrder.account_id == acct.id,
                m.PositionOrder.position_id.in_(changed), m.PositionOrder.previous_ticket.is_not(None),
                m.PositionOrder.command_id.is_not(None), m.PositionOrder.archive_id.is_(None))):
            pos = changed[leg.position_id]
            if (leg.ticket == pos.ticket and leg.opened and leg.facts.get("action") == "close"
                    and Decimal(leg.facts.get("remaining_lots", "-1")) == Decimal(pos.remaining_lots)):
                openings[pos.id] = leg.opened if pos.id not in openings else None
    return openings


def same_order(pos, order, openings):
    from .archive import stamp

    anchor = pos.anchor
    opened = ((anchor.get("open_time") or anchor["broker_time"]) if pos.ticket == anchor["ticket"]
              else openings.get(pos.id))
    if not opened:
        return False
    current = order.get("open_time") or order["broker_time"]
    return (pos.ticket == order["ticket"] and pos.status == "open" and order["status"] == "position"
            and anchor["symbol"] == order["symbol"] and anchor["order_type"] == order["order_type"]
            and (stamp(opened) or opened) == (stamp(current) or current)
            and Decimal(anchor["open_price"]) == Decimal(order["open_price"])
            and Decimal(pos.remaining_lots) == Decimal(order["lots"]))


def enrich_orders(db, acct, orders):
    tickets = {o["ticket"] for o in orders if o["status"] == "position"}
    if not tickets:
        return
    pairs = db.execute(select(m.Position, m.Assignment).outerjoin(m.Assignment,
        (m.Assignment.account_id == m.Position.account_id) & (m.Assignment.position_id == m.Position.id)
        & m.Assignment.ended_at.is_(None)).where(m.Position.account_id == acct.id,
            m.Position.status == "open", m.Position.ticket.in_(tickets))).all()
    openings = current_openings(db, acct, (p for p,g in pairs))
    for order in orders:
        found = [(p, g) for p, g in pairs if same_order(p, order, openings)]
        if len(found) == 1:
            pos, grant = found[0]
            order["position"] = {"position_id": pos.id, "group_id": pos.group_id,
                "source_plan_id": pos.source_plan_id, "manager_plan_id": grant.plan_id if grant else None,
                "generation": grant.generation if grant else None, "managed_version": grant.version if grant else None, "initial_sl": pos.anchor.get("risk_sl", pos.anchor["sl"]),
                "risk_basis": pos.anchor.get("risk_basis", "entry" if pos.source_plan_id else "adoption"),
                "original_lots": pos.anchor["lots"]}


def attach_external(db, acct, plan, order, *, group=None):
    from ..storage import now_ms
    from .domain import digest, fail

    if db.scalar(select(m.Position.id).where(m.Position.account_id == acct.id,
            m.Position.ticket == order["ticket"], m.Position.status != "closed")):
        fail("MANAGEMENT_CONFLICT", "该持仓已有管理关系，请从原计划调整或转交")
    origin = digest([acct.id, order["ticket"], order["symbol"], order.get("open_time") or order["broker_time"],
                     order["order_type"], order["open_price"]])
    if db.scalar(select(m.Position.id).where(m.Position.account_id == acct.id, m.Position.origin_key == origin)):
        fail("TICKET_CONFLICT", "此券商身份已结束，请核对持仓")
    if group is None:
        group = m.TradingGroup(account_id=acct.id, symbol=order["symbol"], direction=order["order_type"])
        db.add(group)
        db.flush()
    elif (group.account_id, group.symbol, group.direction) != (acct.id, order["symbol"], order["order_type"]):
        fail("INCOMPATIBLE_POSITION", "同一交易组只可接管本账户同品种同方向持仓")
    pos = m.Position(account_id=acct.id, group_id=group.id, origin_key=origin, anchor=order,
                     remaining_lots=order["lots"], ticket=order["ticket"])
    db.add(pos)
    db.flush()
    db.add(m.PositionOrder(account_id=acct.id, position_id=pos.id, ticket=order["ticket"],
        symbol=order["symbol"], opened=order.get("open_time") or order["broker_time"],
        facts={"order":order, "action":"attach"}))
    db.add(m.Assignment(account_id=acct.id, position_id=pos.id, plan_id=plan.id, version=plan.version,
                        generation=1, started_at=now_ms()))
    db.flush()
    return pos

def link_archive(db, acct, closed):
    index = identity_index(db, acct)
    known = set(db.scalars(select(m.PositionOrder.archive_id).where(m.PositionOrder.account_id == acct.id,
                           m.PositionOrder.archive_id.in_(closed.keys()))))
    for ident, row in closed.items():
        pos = match_archive(index, row)
        if pos and ident not in known:
            db.add(m.PositionOrder(account_id=acct.id, position_id=pos.id, archive_id=ident,
                ticket=row.ticket, symbol=row.symbol, opened=row.opened, facts={"action":"realized"}))
