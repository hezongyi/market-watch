"""History projections from explicit plan/order evidence only."""

from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from . import models as m
from .archive_query import net, public
from .domain import fail
from .positions import describe, identity_index, match_archive_detail, realized


def _event_stamp(value):
    if not value:
        return None
    return datetime.fromtimestamp(value / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _lifecycle(db, plan):
    """Return the durable end fact for an archived plan, including no-trade plans."""
    events = list(db.scalars(select(m.Event).where(
        m.Event.account_id == plan.account_id, m.Event.plan_id == plan.id,
        m.Event.kind.in_(("plan_completed", "plan_expired", "plan_archived", "management_released", "position_transferred")))
        .order_by(m.Event.observed_at.desc(), m.Event.id.desc())))
    archive_event = next((event for event in events if event.kind == "plan_archived"), None)
    voided = bool(archive_event and (archive_event.payload or {}).get("reason") == "voided")
    end = next((event for event in events if event.kind != "plan_archived"), archive_event)
    if end is None:
        return None
    payload = end.payload or {}
    if voided:
        outcome = "已作废"
    elif end.kind == "management_released":
        outcome = "已解除管理"
    elif end.kind == "position_transferred":
        outcome = "已转交"
    elif end.kind == "plan_archived":
        outcome = "已归档"
    elif end.kind == "plan_completed":
        outcome = "已平仓"
    elif payload.get("reason") == "entry_refused":
        outcome = "未成交 · 券商拒绝"
    elif payload.get("reason") == "user_stopped":
        outcome = "未成交 · 主动停止"
    elif payload.get("reason") == "user_cancelled" and not payload.get("ticket"):
        outcome = "未成交 · 主动取消"
    elif payload.get("entry_cancelled") or payload.get("reason") == "entry_expired":
        outcome = "未成交 · 挂单已撤销"
    elif payload.get("reason") == "entry_deadline":
        outcome = "未触发 · 到期结束"
    elif payload.get("reason") == "verified_flat":
        outcome = "已平仓"
    else:
        outcome = "已结束"
    revision = db.get(m.Revision, (plan.id, plan.approved_version or plan.version))
    spec = revision.spec if revision else {}
    steps = spec.get("steps", [])
    step = next((step for step in steps if step.get("intent", {}).get("action") == "open"),
                steps[0] if steps else None)
    symbol = (step or {}).get("intent", {}).get("symbol")
    return {"started": _event_stamp(revision.created_at if revision else None),
            "ended": _event_stamp(end.occurred_at or end.observed_at) if end.kind != "plan_archived" else None,
            "archived_at": _event_stamp(archive_event.observed_at) if archive_event else None,
            "delegated": end.kind in {"management_released","position_transferred"},
            "outcome": outcome, "symbol": symbol}


def _in_range(value, start, end):
    if not value:
        return not start and not end
    day = value[:10]
    return (not start or day >= start) and (not end or day < end)


def history(db, acct, q):
    try:
        start = date.fromisoformat(q.start).isoformat() if q.start else None
        end = date.fromisoformat(q.end).isoformat() if q.end else None
    except ValueError:
        fail("INVALID_ARGUMENT", "Invalid calendar date")
    if start and end and start >= end:
        fail("INVALID_ARGUMENT", "End must follow start")

    order_query = select(m.ArchiveOrder).where(
        m.ArchiveOrder.account_id == acct.id, m.ArchiveOrder.kind == "closed")
    if q.symbol:
        order_query = order_query.where(m.ArchiveOrder.symbol == q.symbol.upper())
    if start:
        order_query = order_query.where(m.ArchiveOrder.ended >= start)
    if end:
        order_query = order_query.where(m.ArchiveOrder.ended < end)
    orders = list(db.scalars(order_query))
    refs = list(db.scalars(select(m.PlanOrderReference).where(
        m.PlanOrderReference.account_id == acct.id)))
    plans = {row.id: row for row in db.scalars(select(m.Plan).where(m.Plan.account_id == acct.id))}
    exact = defaultdict(set)
    ticket_candidates = defaultdict(set)
    fill_refs = set()
    for ref in refs:
        if ref.order_type not in {"sell_limit","buy_limit","sell_stop","buy_stop"} or ref.evidence_kind=="broker_entry_filled":
            fill_refs.add(ref.plan_id)
        if ref.opened:
            exact[(ref.ticket, ref.symbol, ref.opened)].add(ref.plan_id)
        ticket_candidates[(ref.ticket, ref.symbol)].add(ref.plan_id)

    index = identity_index(db, acct)
    details = {}
    grouped = defaultdict(list)
    unlinked = ambiguous = linked = 0
    for row in orders:
        if not row.opened:
            unlinked += 1
            continue
        key = (row.ticket, row.symbol, row.opened)
        matches = exact.get(key, set())
        position, boundary_issue = match_archive_detail(index, row)
        if boundary_issue:
            if boundary_issue == "ambiguous_boundary":
                ambiguous += 1
            else:
                unlinked += 1
            continue
        if position:
            participants = {g.plan_id for g in index[2][position.id]}
            if position.source_plan_id:
                participants.add(position.source_plan_id)
            if participants and matches <= participants:
                for pid in participants:
                    grouped[pid].append(row)
                    details[pid, row.id] = {
                        "position_id": position.id, "group_id": position.group_id,
                        "source_plan_id": position.source_plan_id,
                        "relation": "opened" if pid == position.source_plan_id else "managed",
                    }
                linked += 1
                continue
        if len(matches) > 1:
            ambiguous += 1
        elif len(matches) == 1:
            plan_id = next(iter(matches))
            grouped[plan_id].append(row)
            linked += 1
        elif ticket_candidates.get((row.ticket, row.symbol)):
            # A reference on a ticket whose opening identity differs cannot prove
            # that this broker record belongs to that lifecycle.
            unlinked += 1
        else:
            unlinked += 1

    entries = []
    if not q.include_voided and q.outcome != "voided":
        for pid, payload in db.execute(select(m.Event.plan_id, m.Event.payload).where(
                m.Event.account_id == acct.id, m.Event.kind == "plan_archived")):
            if payload.get("reason") == "voided":
                plans.pop(pid, None)
                grouped.pop(pid, None)
    linked = len({o.id for rows in grouped.values() for o in rows})
    for plan_id, rows in grouped.items():
        plan = plans.get(plan_id)
        if not plan:
            continue
        meta = _lifecycle(db, plan) if plan.state in {"archived", "released", "transferred", "completed", "expired"} else None
        outcome = meta["outcome"] if meta else {
            "released": "已解除管理", "transferred": "已转交", "completed": "已平仓",
            "active": "管理中 · 已有平仓", "paused_entries": "暂停新增 · 已有平仓"
        }.get(plan.state, "已有平仓记录")
        ordered = sorted(rows, key=lambda row: (row.ended or "", row.id))
        amounts = [net(row) for row in ordered]
        complete_net = all(amount is not None and not source_only for amount, source_only in amounts)
        entries.append({
            "plan_id": plan.id,
            "relation": "opened" if any(details.get((plan.id, o.id), {}).get("relation") == "opened"
                                        for o in rows) else "managed" if any((plan.id, o.id) in details for o in rows)
                                        else "confirmed",
            "state": plan.state,
            "title": (db.get(m.Revision, (plan.id, plan.approved_version or plan.version)).spec or {}).get("title"),
            "approved_version": plan.approved_version,
            "started": min((row.opened for row in ordered if row.opened), default=None),
            "ended": meta["ended"] if meta else None,
            "archived_at": meta["archived_at"] if meta else None,
            "last_close_at": max((row.ended for row in ordered if row.ended), default=None),
            "symbol": ordered[0].symbol if len({row.symbol for row in ordered}) == 1 else None,
            "outcome": outcome,
            "traded": True,
            "order_count": len(ordered),
            "net": format(sum((amount for amount, _ in amounts if amount is not None), Decimal(0)), ".10f") if complete_net else None,
            "net_complete": complete_net,
            "orders": [{**public(row, acct),
                        "net": format(amount, ".10f") if amount is not None and not source_only else None,
                        "net_complete": amount is not None and not source_only,
                        "reported_profit": row.facts.get("profit"),
                        **details.get((plan_id, row.id), {"relation": "confirmed"})}
                       for row, (amount, source_only) in zip(ordered, amounts, strict=True)],
        })

    # An archived opportunity can be a valid OMS result without a broker close.
    # Keep it in plan history so an untriggered or cancelled watch is reviewable.
    for plan_id, plan in plans.items():
        if plan.state not in {"archived","transferred","released"} or plan_id in grouped:
            continue
        meta = _lifecycle(db, plan)
        if meta is None:
            continue
        has_fill = plan.id in fill_refs
        if not has_fill:
            commands = db.scalars(select(m.Command).where(
                m.Command.account_id == acct.id, m.Command.plan_id == plan.id,
                m.Command.state == "succeeded")).all()
            has_fill = any((command.payload or {}).get("action") == "open" and
                           ((command.result or {}).get("order") or {}).get("status") == "position"
                           for command in commands)
        if has_fill and not meta["delegated"]:
            continue
        if not _in_range(meta["ended"] or meta["archived_at"], start, end):
            continue
        if q.symbol and (meta["symbol"] or "").upper() != q.symbol.upper():
            continue
        entries.append({"plan_id": plan.id, "relation": "none", "state": plan.state,
                        "title": (db.get(m.Revision, (plan.id, plan.approved_version or plan.version)).spec or {}).get("title"),
                        "approved_version": plan.approved_version, "started": meta["started"],
                        "ended": meta["ended"], "symbol": meta["symbol"], "order_count": 0,
                        "net": None, "net_complete": False, "outcome": meta["outcome"],
                        "traded": bool(has_fill), "archived_at": meta["archived_at"], "orders": []})
    if q.outcome:
        def matches(item):
            label = item["outcome"]
            if q.outcome == "unfilled":
                return label.startswith(("未触发", "未成交")) or (
                    item.get("traded") is False and label not in {"已作废", "已解除管理", "已转交"})
            return label in {
                "closed": {"已平仓"},
                "cancelled": {"未成交 · 主动停止", "未成交 · 主动取消", "未成交 · 挂单已撤销"},
                "rejected": {"未成交 · 券商拒绝"},
                "transferred": {"已转交"},
                "released": {"已解除管理"},
                "voided": {"已作废"},
            }[q.outcome]

        entries = [item for item in entries if matches(item)]
        included = {item["plan_id"] for item in entries}
        grouped = {pid: rows for pid, rows in grouped.items() if pid in included}
        linked = len({row.id for rows in grouped.values() for row in rows})
    entries.sort(key=lambda item: (item["ended"] or item.get("last_close_at") or item["started"] or "", item["plan_id"]), reverse=True)
    page = entries[q.cursor:q.cursor + q.limit]
    # Attach lifecycle context only for the positions on this page. The filter and
    # net total still apply strictly to matching broker closes, never to assignments.
    member_ids = {o["position_id"] for p in page for o in p["orders"] if o.get("position_id")}
    changes = defaultdict(list)
    if member_ids:
        query = (select(m.RuleRun.position_id, m.Command).join(m.Command, m.Command.id == m.RuleRun.command_id)
                 .where(m.RuleRun.account_id == acct.id, m.Command.account_id == acct.id,
                        m.RuleRun.position_id.in_(member_ids), m.Command.state == "succeeded")
                 .order_by(m.Command.updated_at, m.Command.id))
        for member, cmd in db.execute(query):
            if cmd.payload["action"] == "modify" and cmd.payload.get("sl"):
                changes[member].append(dict(command_id=cmd.id, plan_id=cmd.plan_id,
                                            confirmed_at=cmd.updated_at, sl=cmd.payload["sl"]))
    for item in page:
        ids = dict.fromkeys(o["position_id"] for o in item["orders"] if o.get("position_id"))
        item["positions"] = [dict(describe(index, index[0][pid]), protections=changes[pid]) for pid in ids]
    return {
        "items": page,
        **realized(row for rows in grouped.values() for row in rows),
        "next_cursor": q.cursor + q.limit if len(entries) > q.cursor + q.limit else None,
        "coverage": {"closed_orders": len(orders), "linked_orders": linked,
                     "unlinked_orders": unlinked, "ambiguous_orders": ambiguous,
                     "plans_with_linked_orders": sum(bool(item["orders"]) for item in entries)},
        "time_basis": "broker_native",
        "summary_scope": "linked_orders_only",
    }
