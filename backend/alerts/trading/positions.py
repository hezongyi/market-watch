"""Only verified fills and explicit remainder evidence may extend the ticket chain."""
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from . import models as m


def link(db, cmd, pos, order, previous=None, *, remaining=None):
    db.add(m.PositionOrder(account_id=cmd.account_id, position_id=pos.id, command_id=cmd.id,
        ticket=order["ticket"], previous_ticket=previous, symbol=order["symbol"],
        opened=order.get("open_time") or (order.get("broker_time") if order["status"]=="position" else None) or pos.anchor.get("open_time") or pos.anchor["broker_time"],
        facts={"order": order, "action": cmd.payload["action"], "remaining_lots": remaining or pos.remaining_lots}))


def fill(db, cmd, order, *, snapshot=None):
    if cmd.payload["action"] != "open" or order["status"] != "position":
        return
    if db.scalar(select(m.Position.id).where(m.Position.account_id == cmd.account_id,
                                             m.Position.origin_key == cmd.id)):
        return
    if db.scalar(select(m.Position.id).where(m.Position.account_id == cmd.account_id,
            m.Position.ticket == order["ticket"], m.Position.status != "closed").limit(1)):
        # A replayed legacy fill must not create a second owner of a ticket
        # already adopted by another plan, even if its origin key differs.
        return
    gate = db.get(m.PlanControl,cmd.plan_id)
    if gate and gate.facts.get("cancel_entry")==cmd.version:
        # A racing fill settles this ticket only. Other touch tickets still need cancellation.
        approved = db.get(m.Revision, (cmd.plan_id, cmd.version))
        touch = approved and (approved.spec.get("entry_policy") or {}).get("mode") == "touch_v1"
        gate.facts = {**gate.facts, "cancel_entry": cmd.version if touch else None,
                      "filled_during_cancel": cmd.id}
        gate.sequence+=1
    run = db.scalar(select(m.RuleRun).where(m.RuleRun.account_id == cmd.account_id,m.RuleRun.command_id == cmd.id))
    from .order_target import verified_fill_time

    snap = snapshot or db.get(m.Account, cmd.account_id).snapshot
    dispatched = db.scalar(select(m.Event).where(m.Event.command_id == cmd.id, m.Event.kind == "command_dispatched"))
    # Verify a contemporaneous broker offset. Delayed historical fills use the
    # explicitly configured broker timezone when a relative exit needs it.
    if dispatched and (cmd.payload.get("gtc") or -15_000 <= snap.get("captured_at", 0) - dispatched.observed_at <= 86_400_000):
        since = dispatched.observed_at
        if cmd.payload.get("gtc"):
            since=max(since,snap.get("captured_at",0)-86_400_000)
        if filled_at := verified_fill_time(snap, order, since=since):
            order = {**order, "filled_at_utc": filled_at}
    if run:
        revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
        if any(step.get("exit_window_seconds") or (step.get("portions") and "filled_at_utc" not in order)
               for step in revision.spec["steps"]):
            from ..storage import now_ms
            order = {**order, "observation_floor":now_ms()}
    if run and run.position_id:
        group = db.get(m.TradingGroup,run.target_id)
        from .scale_review import first_opportunity_fill
        if first_opportunity_fill(db,cmd,run):
            group.adds += 1
        db.add(m.ConditionState(plan_id=cmd.plan_id,version=cmd.version,step_id=cmd.step_id,
            evidence=dict(consumed=True,confirmed=True,filled=True,anchor=order,command_id=cmd.id,
                          ticket=order["ticket"],handoff_id=cmd.id)))
    else:
        group = None
        if run:
            revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
            if run.evidence.get("touch_part"):
                group = db.scalar(select(m.TradingGroup).join(m.Position, m.Position.group_id == m.TradingGroup.id)
                    .join(m.Command, m.Command.id == m.Position.origin_key)
                    .where(m.Command.account_id == cmd.account_id, m.Command.plan_id == cmd.plan_id,
                           m.Command.version == cmd.version).limit(1))
            elif revision.spec.get("split_entry"):
                opening_ids = [step["id"] for step in revision.spec["steps"][:2]]
                group = db.scalar(select(m.TradingGroup).join(m.Position, m.Position.group_id == m.TradingGroup.id)
                    .join(m.Command, m.Command.id == m.Position.origin_key)
                    .where(m.Command.account_id == cmd.account_id, m.Command.plan_id == cmd.plan_id,
                           m.Command.version == cmd.version, m.Command.step_id.in_(opening_ids)).limit(1))
        if group is None:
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
            for step in revision.spec["steps"]:
                if policy := (step.get("condition") or {}).get("scale"):
                    group.budget = {**group.budget, "total_lots":policy["total_lots"]}
        evidence=dict(consumed=True,confirmed=True,filled=True,anchor=order,command_id=cmd.id,
                      portion_basis=order["lots"],position_id=pos.id,ticket=pos.ticket)
        alias = run.evidence.get("capture_parent", cmd.step_id)
        if part := run.evidence.get("touch_part"):
            root = db.get(m.ConditionState, (cmd.plan_id,cmd.version,part["parent"]))
            if root and root.evidence.get("touch"):
                info = root.evidence["touch"]
                root.evidence = {**root.evidence,"touch":{**info,"triggered":True}}
                alias = part["parent"] if not root.evidence.get("position_id") else part["alias"]
        state=db.get(m.ConditionState,(cmd.plan_id,cmd.version,alias))
        if state:
            if state.evidence.get("stop_cancel"):
                evidence.update(stop_cancel=None, cancelling=False, stop_cursor=None,
                                reason=None, status="managing")
            if state.evidence.get("reason") == "entry_cancelled":
                from ..storage import now_ms
                from .schemas import PlanSpec
                plan = db.get(m.Plan, cmd.plan_id)
                if (plan.state == "expired" and plan.approved_version == cmd.version
                        and not PlanSpec.model_validate(revision.spec).management_due(now_ms())):
                    plan.state = "paused_entries"
                evidence.update(reason="FILL_AFTER_CANCEL", status="managing", cancellation_conflict=True)
            state.evidence={**state.evidence,**evidence}
        else:
            db.add(m.ConditionState(plan_id=cmd.plan_id,version=cmd.version,step_id=alias,
                                    evidence=evidence))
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
    from .events import event

    if acct.snapshot.get("reconcile_next_snapshot"):
        return False
    from .coordination import pending_risk
    if pending_risk(db,acct,plan):
        return False
    positions = list(db.scalars(select(m.Position).join(m.Assignment,
        (m.Assignment.account_id == m.Position.account_id) & (m.Assignment.position_id == m.Position.id))
        .where(m.Assignment.account_id == acct.id, m.Assignment.plan_id == plan.id,
               m.Assignment.version == plan.approved_version)))
    if any(row.evidence.get("opening") and row.evidence.get("command") for row in db.scalars(
            select(m.ConditionState).where(m.ConditionState.plan_id==plan.id,
                                          m.ConditionState.version==plan.approved_version))):
        return False
    moved = {c.evidence["position_id"] for c in db.scalars(select(m.ConditionState).where(
        m.ConditionState.plan_id == plan.id, m.ConditionState.version == plan.approved_version))
        if c.evidence.get("transferred_to") and c.evidence.get("position_id")}
    positions = [p for p in positions if p.id not in moved]
    from .plan_engine import verified_flat
    visible = {o["ticket"] for o in acct.snapshot.get("orders", [])}
    if not verified_flat(tuple((p.status, Decimal(p.remaining_lots), p.ticket in visible) for p in positions)):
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


def archive_boundary(index, pos, row):
    from .archive import stamp

    attach = next((leg for leg in index[3].get(pos.id, [])
                   if leg.facts.get("action") == "attach"), None)
    if not attach:
        return None
    boundary = attach.facts.get("broker_boundary")
    if not boundary or not row.ended:
        return "ambiguous_boundary"
    ended = stamp(row.ended) or row.ended
    if ended < boundary:
        return "before_takeover"
    if ended == boundary:
        return "ambiguous_boundary"
    return None


def match_archive_detail(index, row):
    positions, identities, _, _ = index
    facts = row.facts
    if not row.opened or not facts.get("open_price") or not facts.get("lots"):
        return None, None
    ids = identities.get((row.ticket, row.symbol, row.opened, facts.get("side"), Decimal(facts["open_price"])), ())
    if len(ids) != 1:
        return None, None
    pos = positions[next(iter(ids))]
    if any(row.id in leg.facts.get("prior_exits",[]) for leg in index[3][pos.id]):
        return None, "before_takeover"
    if not 0 < Decimal(facts["lots"]) <= Decimal(pos.anchor["lots"]):
        return None, None
    reason = archive_boundary(index, pos, row)
    if reason:
        return None, reason
    return pos, None


def match_archive(index, row):
    pos, _ = match_archive_detail(index, row)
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
        occupied.update(active_legacy_tickets(db, acct))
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
    from .archive import broker_fact, natural_key
    from .replay_clock import event_ms, replay_zone
    zone = replay_zone(acct.identity)
    recorded = {r.id: r.facts for r in db.scalars(select(m.ArchiveOrder).where(
        m.ArchiveOrder.account_id == acct.id, m.ArchiveOrder.ticket.in_(tickets),
        m.ArchiveOrder.kind == "position"))}
    for order in orders:
        if order["status"] == "position":
            facts = broker_fact(order)
            at = event_ms(recorded.get(natural_key(acct.id, facts), facts), "opened", zone)
            if at is not None:
                order["replay_open_ms"] = at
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
    from .archive import broker_fact, natural_key
    prior = {natural_key(acct.id,broker_fact(o)) for o in acct.snapshot.get("history",[])
             if o["ticket"]==order["ticket"] and o["status"]=="closed"}
    prior.update(natural_key(acct.id,facts) for facts in closed_evidence(db,acct,{order["ticket"]}))
    clock = acct.snapshot.get("broker_clock")
    try:
        boundary = datetime.fromtimestamp(clock, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if clock else None
    except (ValueError, OverflowError, OSError):
        boundary = None
    db.add(m.PositionOrder(account_id=acct.id, position_id=pos.id, ticket=order["ticket"],
        symbol=order["symbol"], opened=order.get("open_time") or order["broker_time"],
        facts={"order":order, "action":"attach","prior_exits":sorted(prior),"broker_boundary":boundary}))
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


def legacy_tickets(db, plan, spec):
    """Read legacy ownership without synthesizing assignments during migration."""
    tickets = {spec["attached"]["ticket"]} if spec.get("attached") else set()
    for row in db.scalars(select(m.ConditionState).where(m.ConditionState.plan_id == plan.id,
            m.ConditionState.version == plan.approved_version)):
        if row.evidence.get("ticket") and not row.evidence.get("transferred_to"):
            tickets.add(row.evidence["ticket"])
    for cmd in db.scalars(select(m.Command).where(m.Command.account_id==plan.account_id,
            m.Command.plan_id==plan.id,m.Command.version==plan.approved_version,m.Command.state=="succeeded")):
        result=cmd.result or {}
        if cmd.payload["action"]=="open" and result.get("order"):
            tickets.add(result["order"]["ticket"])
        if result.get("remaining_ticket"):
            tickets.add(result["remaining_ticket"])
    return tickets


def require_unclaimed(db, acct, ticket, plan_id):
    """Legacy implicit rules and upgraded grants must agree under the account lock."""
    from .domain import fail

    if db.scalar(select(m.Assignment.plan_id).join(m.Position,m.Position.id==m.Assignment.position_id)
            .where(m.Position.account_id==acct.id,m.Position.ticket==ticket,
                   m.Assignment.account_id==acct.id,m.Assignment.ended_at.is_(None),
                   m.Assignment.plan_id!=plan_id)):
        fail("MANAGEMENT_CONFLICT","持仓已有管理计划，请通过转交调整")
    if ticket in active_legacy_tickets(db, acct, plan_id):
        fail("MANAGEMENT_CONFLICT","旧计划仍在管理此持仓，请先核对原计划")


def active_legacy_tickets(db, acct, plan_id=None):
    occupied = set()
    for plan,rev in db.execute(select(m.Plan,m.Revision).join(m.Revision,
            (m.Plan.id==m.Revision.plan_id)&(m.Plan.approved_version==m.Revision.version))
            .where(m.Plan.account_id==acct.id,m.Plan.id!=plan_id,
                   m.Plan.state.in_(["active","approved","paused_entries","expiring","expired"]))):
        if rev.spec.get("schema_version",1)==1 and (plan.state!="expired" or any(
                s.get("condition",{}).get("capture") for s in rev.spec["steps"])):
            occupied.update(legacy_tickets(db,plan,rev.spec))
    return occupied


def restore_legs(db, acct, source, pos):
    """The verified receipt chain is authoritative, never ticket numbering."""
    existing = set(db.scalars(select(m.PositionOrder.command_id).where(
        m.PositionOrder.account_id==acct.id,m.PositionOrder.position_id==pos.id,
        m.PositionOrder.command_id.is_not(None))))
    if source.id not in existing:
        link(db, source, pos, pos.anchor, remaining=pos.anchor["lots"])
    for cmd in db.scalars(select(m.Command).where(m.Command.account_id==acct.id,
            m.Command.plan_id==source.plan_id,m.Command.version==source.version,m.Command.state=="succeeded")):
        if (cmd.id not in existing and cmd.payload["action"]=="close" and
                (cmd.result or {}).get("remaining_order")):
            rest=cmd.result["remaining_order"]
            link(db,cmd,pos,rest,cmd.payload["ticket"],remaining=rest["lots"])


def restore_missing_legacy_links(db,acct):
    """Repair only a legacy journal that uniquely proves today's exact remainder."""
    from ..capabilities.context import CapabilityError
    from .order_positions import remaining_position

    for pos,source in db.execute(select(m.Position,m.Command).join(m.Command,
            (m.Command.id==m.Position.origin_key)&(m.Command.account_id==m.Position.account_id))
            .where(m.Position.account_id==acct.id,m.Position.status=="open",
                   m.Position.source_plan_id==m.Command.plan_id,m.Command.state=="succeeded")):
        rev=db.get(m.Revision,(source.plan_id,source.version))
        if not rev or rev.spec.get("schema_version",1)!=1 or source.payload.get("action")!="open":
            continue
        original=(source.result or {}).get("order")
        if not original:
            continue
        if original!=pos.anchor and original.get("status")=="pending":
            fill_event=db.scalar(select(m.Event).where(m.Event.account_id==acct.id,
                m.Event.source_key=="fill:"+source.id))
            if not fill_event or (fill_event.payload.get("order") or {})!=pos.anchor:
                continue
        elif original!=pos.anchor:
            continue
        try:
            ticket,qty,_=remaining_position(db,source.plan_id,source.version,original,single_entry=True)
        except CapabilityError:
            continue
        if ticket==pos.ticket and qty==Decimal(pos.remaining_lots):
            restore_legs(db,acct,source,pos)
    db.flush()


def closed_evidence(db,acct,tickets):
    # Raw bridge facts only. Merged workbook fields and inferred opening times
    # must never count as broker proof of a closed position.
    return db.scalars(select(m.ArchiveEvidence.facts).join(m.ArchiveOrder).where(
        m.ArchiveOrder.account_id==acct.id,m.ArchiveOrder.ticket.in_(tickets),
        m.ArchiveOrder.kind=="closed",m.ArchiveEvidence.source=="bridge"))


def settle_broker_exits(db, acct, snapshot):
    """Close only a uniquely identified, fully accounted broker lifecycle.

    A disappearing ticket, a historical partial exit or an imported statement
    alone cannot prove the current remainder was sold. Avoid racing a command
    which may still report a replacement ticket.
    """
    from collections import defaultdict

    from ..storage import now_ms
    from .archive import broker_fact, natural_key, stamp
    from .domain import ACTIVE
    from .events import event

    if (not snapshot.get("broker_online") or not snapshot.get("complete") or snapshot.get("errors")
            or snapshot.get("reconcile_next_snapshot") or not snapshot.get("history")):
        return
    present = {o["ticket"] for o in snapshot["orders"]}
    closed = {o["ticket"] for o in snapshot["history"] if o["status"]=="closed"} - present
    if not closed or not db.scalar(select(m.Position.id).where(m.Position.account_id==acct.id,
            m.Position.status=="open",m.Position.ticket.in_(closed))):
        return
    if db.scalar(select(m.Command.id).where(m.Command.account_id==acct.id,m.Command.state.in_(ACTIVE))):
        snapshot["retry_settlement"] = True
        return
    index=identity_index(db,acct)
    rows=defaultdict(dict)
    facts_by_id={natural_key(acct.id,f):f for f in closed_evidence(db,acct,closed)}
    for order in snapshot["history"]:
        if order["status"]=="closed":
            fact=broker_fact(order)
            facts_by_id[natural_key(acct.id,fact)]=fact
    for facts in facts_by_id.values():
        if not facts["opened"] or not facts["ended"] or facts["ended"] < facts["opened"]:
            continue
        key=(facts["ticket"],facts["symbol"],facts["opened"],facts["side"],Decimal(facts["open_price"]))
        matches=index[1].get(key,())
        if len(matches)==1:
            rows[next(iter(matches))][natural_key(acct.id,facts)]=facts
    at=now_ms()
    for pid, exits in rows.items():
        pos=index[0][pid]
        if pos.status!="open" or pos.ticket not in closed:
            continue
        # For a replacement only the amount outstanding when this ticket
        # opened counts. For retained tickets include all earlier partials.
        initial = [leg for leg in index[3][pid] if leg.ticket==pos.ticket
                   and leg.previous_ticket!=pos.ticket and leg.facts.get("action")!="modify"]
        if len(initial)!=1 or not stamp(initial[0].opened):
            continue
        leg=initial[0]
        if leg.facts.get("action")=="attach":
            boundary = leg.facts.get("broker_boundary")
            if not boundary or boundary < stamp(leg.opened):
                # Old handoffs cannot distinguish a late pre-attach partial.
                continue
            exits = {key:f for key,f in exits.items() if f["ended"] > boundary}
        original=Decimal(leg.facts["order"]["lots"])
        if pos.anchor.get("scale_extended") and pos.ticket == pos.anchor["ticket"] and leg.command_id == pos.origin_key:
            original = Decimal(pos.anchor["lots"])
        for key in leg.facts.get("prior_exits",[]):
            exits.pop(key,None)
        amounts=[Decimal(f["lots"]) for f in exits.values() if f["ticket"]==pos.ticket and f["opened"]==stamp(leg.opened)]
        if not amounts or min(amounts)<=0 or sum(amounts)!=original or original<Decimal(pos.remaining_lots):
            continue
        pos.status="closed"
        pos.remaining_lots="0"
        for grant in index[2][pid]:
            if grant.ended_at is None:
                grant.ended_at=at
                event(db,acct,"position_closed_by_broker",{"position_id":pid,"ticket":pos.ticket,
                    "reason":"verified_flat","archive_ids":sorted(exits)},plan_id=grant.plan_id,
                    key="broker-flat:"+pid)
