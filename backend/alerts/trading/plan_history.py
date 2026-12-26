"""History projections from explicit plan/order evidence only."""

from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select

from . import models as m
from .archive_query import net, public
from .domain import fail
from .plan_outcome import LEGACY_LABELS, matches_outcome, outcome_code, withdrawal_reason
from .positions import describe, identity_index, match_archive_detail, realized


def _event_stamp(value):
    if not value:
        return None
    return datetime.fromtimestamp(value / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _lifecycle(events, revision):
    """Keep the execution outcome even when the plan was subsequently voided."""
    archive_event = next((event for event in events if event.kind == "plan_archived"), None)
    voided = bool(archive_event and (archive_event.payload or {}).get("reason") == "voided")
    end = next((event for event in events if event.kind != "plan_archived"), archive_event)
    if end is None:
        return None
    code = outcome_code(end.kind, end.payload or {})
    outcome = "已作废" if voided else LEGACY_LABELS[code]
    spec = revision.spec if revision else {}
    steps = spec.get("steps", [])
    step = next((step for step in steps if step.get("intent", {}).get("action") == "open"),
                steps[0] if steps else None)
    symbol = (step or {}).get("intent", {}).get("symbol")
    return {"started": _event_stamp(revision.created_at if revision else None),
            "ended": _event_stamp(end.occurred_at or end.observed_at) if end.kind != "plan_archived" else None,
            "archived_at": _event_stamp(archive_event.observed_at) if archive_event else None,
            "delegated": end.kind in {"management_released","position_transferred"},
            "outcome": outcome, "outcome_code": code, "voided": voided, "symbol": symbol}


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
    events = defaultdict(list)
    for event in db.scalars(select(m.Event).where(
            m.Event.account_id == acct.id,
            m.Event.kind.in_(("plan_completed", "plan_expired", "plan_archived",
                              "management_released", "position_transferred")))
            .order_by(m.Event.observed_at.desc(), m.Event.id.desc())):
        events[event.plan_id].append(event)
        if (not q.include_voided and q.outcome != "voided" and event.kind == "plan_archived"
                and (event.payload or {}).get("reason") == "voided"):
            plans.pop(event.plan_id, None)
            grouped.pop(event.plan_id, None)
    # Batch the selected revisions. Direct orders without any linked history need no spec.
    wanted = set(grouped) | {pid for pid, plan in plans.items()
                             if plan.state in {"archived", "released", "transferred"}}
    revisions = {r.plan_id: r for r in db.execute(
        select(m.Revision.plan_id, m.Revision.created_at, m.Revision.spec)
        .join(m.Plan, m.Plan.id == m.Revision.plan_id)
        .where(m.Revision.account_id == acct.id, m.Plan.account_id == acct.id,
               m.Revision.plan_id.in_(wanted),
               m.Revision.version == func.coalesce(m.Plan.approved_version, m.Plan.version)))}

    # Most histories have no cancellations. Load only the matching plans in one batch.
    withdrawals = {}
    for pid in wanted:
        terminal_event = next((e for e in events[pid] if e.kind != "plan_archived"), None)
        if terminal_event and outcome_code(terminal_event.kind, terminal_event.payload or {}) == "withdrawn":
            withdrawals[pid] = terminal_event.payload or {}
    reasons = {}
    if withdrawals:
        for pid, version, flags, evidence in db.execute(
            select(m.Plan.id, m.Plan.approved_version, m.PlanControl.facts, m.ConditionState.evidence)
            .select_from(m.Plan)
            .outerjoin(m.PlanControl, m.PlanControl.plan_id == m.Plan.id)
            .outerjoin(m.ConditionState, (m.ConditionState.plan_id == m.Plan.id)
                       & (m.ConditionState.version == m.Plan.approved_version))
            .where(m.Plan.account_id == acct.id, m.Plan.id.in_(withdrawals))
        ):
            reason = withdrawal_reason(withdrawals[pid], [evidence or {}], flags or {}, version)
            if reason:
                reasons[pid] = reason

    linked = len({o.id for rows in grouped.values() for o in rows})
    for plan_id, rows in grouped.items():
        plan = plans.get(plan_id)
        if not plan:
            continue
        meta = _lifecycle(events[plan_id], revisions.get(plan_id)) if plan.state in {"archived", "released", "transferred", "completed", "expired"} else None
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
            "title": (revisions[plan_id].spec or {}).get("title") if plan_id in revisions else None,
            "approved_version": plan.approved_version,
            "started": min((row.opened for row in ordered if row.opened), default=None),
            "ended": meta["ended"] if meta else None,
            "archived_at": meta["archived_at"] if meta else None,
            "last_close_at": max((row.ended for row in ordered if row.ended), default=None),
            "symbol": ordered[0].symbol if len({row.symbol for row in ordered}) == 1 else None,
            "outcome": outcome,
            "outcome_code": meta["outcome_code"] if meta else {
                "released": "released", "transferred": "transferred", "completed": "closed",
            }.get(plan.state, "partial"),
            "voided": bool(meta and meta["voided"]),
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
    candidates = [pid for pid, plan in plans.items() if plan.state in {"archived", "transferred", "released"}
                  and pid not in grouped and pid not in fill_refs]
    if candidates:
        for command in db.execute(select(m.Command.plan_id, m.Command.payload, m.Command.result).where(
                m.Command.account_id == acct.id, m.Command.plan_id.in_(candidates), m.Command.state == "succeeded")):
            if ((command.payload or {}).get("action") == "open"
                    and ((command.result or {}).get("order") or {}).get("status") == "position"):
                fill_refs.add(command.plan_id)
    for plan_id, plan in plans.items():
        if plan.state not in {"archived","transferred","released"} or plan_id in grouped:
            continue
        meta = _lifecycle(events[plan_id], revisions.get(plan_id))
        if meta is None:
            continue
        has_fill = plan.id in fill_refs
        if has_fill and not meta["delegated"]:
            continue
        if not _in_range(meta["ended"] or meta["archived_at"], start, end):
            continue
        if q.symbol and (meta["symbol"] or "").upper() != q.symbol.upper():
            continue
        entries.append({"plan_id": plan.id, "relation": "none", "state": plan.state,
                        "title": (revisions[plan_id].spec or {}).get("title") if plan_id in revisions else None,
                        "approved_version": plan.approved_version, "started": meta["started"],
                        "ended": meta["ended"], "symbol": meta["symbol"], "order_count": 0,
                        "net": None, "net_complete": False, "outcome": meta["outcome"],
                        "outcome_code": meta["outcome_code"], "voided": meta["voided"],
                        "traded": bool(has_fill), "archived_at": meta["archived_at"], "orders": []})
    for item in entries:
        if item["outcome_code"] == "withdrawn":
            item["withdrawal_reason"] = reasons.get(item["plan_id"])
    if q.outcome:
        entries = [item for item in entries if matches_outcome(item, q.outcome)]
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
