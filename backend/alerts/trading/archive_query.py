"""Read archive facts using native broker dates (end exclusive)."""

import re
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import and_, func, or_, select

from . import models as m
from .domain import fail


def public(row, acct):
    facts = dict(row.facts)
    if facts.get("profit") is not None and "statement" in facts["sources"]:
        if (
            all(facts.get(k) is not None for k in ("commission", "swap", "tax"))
            and row.kind == "closed"
        ):
            facts["net"] = str(
                sum(Decimal(facts[k]) for k in ("profit", "commission", "swap", "tax"))
            )
    return {
        **facts,
        "id": row.id,
        "account_id": acct.id,
        "currency": acct.identity.get("currency") or None,
        "account_source": {"broker": acct.identity.get("broker") or "历史账户",
                           "login": acct.identity.get("login") or "",
                           "currency": acct.identity.get("currency") or None},
        "time_basis": "broker_native",
        "opened": row.opened,
        "ended": row.ended,
    }


def net(row):
    """Known realized amount and whether it preserves a source-only workbook PL."""
    facts = row.facts
    if facts.get("net") is not None:
        return _decimal(facts["net"]), False
    if "workbook" in facts.get("sources", []) and not any(
        source in facts.get("sources", []) for source in ("bridge", "statement")
    ):
        return _decimal(facts.get("profit")), True
    fields = [_decimal(facts.get(key)) for key in ("profit", "commission", "swap")]
    if "statement" in facts.get("sources", []):
        fields.append(_decimal(facts.get("tax")))
    return (sum(fields, Decimal(0)), False) if all(value is not None for value in fields) else (None, False)


def _decimal(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (ArithmeticError, ValueError, TypeError):
        return None


def symbols(db, acct, q):
    """Symbols with matching records, before symbol filtering or pagination."""
    base, _ = query_scope(acct, q, include_symbol=False)
    r = m.ArchiveOrder
    if q.group == "cash":
        return {"items": []}
    values = db.scalars(
        base.with_only_columns(r.symbol)
        .where(
            r.symbol.is_not(None),
            r.symbol != "",
        )
        .distinct()
        .order_by(r.symbol)
    )
    return {"items": list(values)}


def query_scope(acct, q, *, include_symbol=True):
    r = m.ArchiveOrder
    try:
        start = date.fromisoformat(q.start).isoformat() if q.start else None
        end = date.fromisoformat(q.end).isoformat() if q.end else None
    except ValueError:
        fail("INVALID_ARGUMENT", "Invalid calendar date")
    if start and end and start >= end:
        fail("INVALID_ARGUMENT", "End must follow start")
    account_ids = [item.id for item in acct] if isinstance(acct, (list, tuple)) else [acct.id]
    base = select(r).where(r.account_id.in_(account_ids))
    if include_symbol and q.symbol:
        base = base.where(r.symbol == q.symbol.upper())
    kinds = {
        "pending_history": ("ended_pending", "cancelled"),
        "cash": ("cash",),
        "closed": ("closed",),
        "held": ("position", "closed"),
    }
    base = base.where(r.kind.in_(kinds[q.group]))
    if q.group == "held":
        # A terminal observation is not a second position alongside its realized leg.
        closed = m.ArchiveOrder.__table__.alias()
        finalized = (
            select(closed.c.id)
            .where(
                closed.c.account_id == r.account_id,
                closed.c.ticket == r.ticket,
                closed.c.kind == "closed",
                closed.c.symbol == r.symbol,
            )
            .exists()
        )
        base = base.where(or_(r.kind == "closed", ~finalized))
    unknown = None
    if start or end:
        missing = r.opened.is_(None) if q.group == "held" else r.ended.is_(None)
        unknown = select(func.count()).select_from(base.where(missing).subquery())
        base = base.where(~missing)
    if start:
        base = base.where(or_(r.ended >= start, and_(r.kind == "position", r.ended.is_(None))))
    if end:
        base = base.where((r.opened if q.group == "held" else r.ended) < end)
    return base, unknown


def orders(db, acct, q):
    r = m.ArchiveOrder
    base, unknown_query = query_scope(acct, q)
    unknown = db.scalar(unknown_query) if unknown_query is not None else 0
    order = func.coalesce(r.ended, r.opened, "")
    if q.cursor:
        parts = q.cursor.split("|")
        if len(parts) not in (2, 3) or not re.fullmatch("[0-9a-f]{64}", parts[1]):
            fail("INVALID_ARGUMENT", "Invalid archive cursor")
        point, ident = parts[:2]
        if len(parts) == 3:
            base = base.where(or_(order < point, and_(order == point, or_(r.id < ident,
                and_(r.id == ident, r.account_id < parts[2])))))
        else:
            base = base.where(or_(order < point, and_(order == point, r.id < ident)))
    rows = list(db.scalars(base.order_by(order.desc(), r.id.desc(), r.account_id.desc()).limit(q.limit + 1)))
    last = rows[q.limit - 1] if len(rows) > q.limit else None
    return {
        "items": [public(r, acct if not isinstance(acct, (list, tuple)) else
                          next(item for item in acct if item.id == r.account_id))
                  for r in rows[: q.limit]],
        "time_basis": "broker_native",
        "unresolved_time_count": unknown,
        "next_cursor": f"{last.ended or last.opened or ''}|{last.id}|{last.account_id}" if last else None,
    }


def pnl(db, acct, q, *, daily=False):
    """Full-history realized P&L under the same account, date and symbol scope."""
    if q.group != "closed":
        return {"eligible": False, "group": q.group, "time_basis": "broker_native"}

    r = m.ArchiveOrder
    base, unknown_query = query_scope(acct, q)
    unresolved = (
        db.scalar(unknown_query)
        if unknown_query is not None
        else db.scalar(select(func.count()).select_from(base.where(r.ended.is_(None)).subquery()))
    ) or 0
    rows = db.scalars(base.where(r.ended.is_not(None)))
    days = {}
    groups = {}
    total = gain = loss = Decimal(0)
    closed_count = unknown_count = source_pl_count = 0
    for row in rows:
        symbol = row.symbol or "未知品种"
        group = groups.setdefault(symbol, {
            "symbol": symbol, "net": Decimal(0), "closed_count": 0,
            "gain_count": 0, "loss_count": 0, "unknown_count": 0,
            "source_pl_count": 0,
        })
        group["closed_count"] += 1
        closed_count += 1
        value, source_pl = net(row)
        if daily:
            day = row.ended[:10]
            days.setdefault(day, Decimal(0))
            if value is None or source_pl:
                days[day] = None
            elif days[day] is not None:
                days[day] += value
        if source_pl and value is not None:
            group["source_pl_count"] += 1
            source_pl_count += 1
        if value is None:
            group["unknown_count"] += 1
            unknown_count += 1
            continue
        group["net"] += value
        total += value
        if value > 0:
            group["gain_count"] += 1
            gain += value
        elif value < 0:
            group["loss_count"] += 1
            loss += value

    items = sorted(
        groups.values(),
        key=lambda item: (-abs(item["net"]), item["symbol"]),
    )
    for item in items:
        item["net"] = format(item["net"], ".10f")
    return {
        **({"daily": {key: format(amount, ".10f") if amount is not None else None
                      for key, amount in days.items()}} if daily else {}),
        "eligible": True,
        "group": q.group,
        "time_basis": "broker_native",
        "total": format(total, ".10f"),
        "gain": format(gain, ".10f"),
        "loss": format(loss, ".10f"),
        "closed_count": closed_count,
        "unknown_count": unknown_count,
        "source_pl_count": source_pl_count,
        "unresolved_time_count": unresolved,
        "items": items,
    }


def detail(db, acct, q):
    row = db.get(m.ArchiveOrder, q.id)
    if not row or row.account_id != acct.id:
        fail("NOT_FOUND", "Unknown order on this account")
    evidence = db.scalars(
        select(m.ArchiveEvidence)
        .where(m.ArchiveEvidence.order_id == row.id)
        .order_by(m.ArchiveEvidence.locator)
    )
    from .positions import describe, identity_index, match_archive
    index = identity_index(db, acct)
    position = match_archive(index, row)
    references = list(db.scalars(select(m.PlanOrderReference).where(
        m.PlanOrderReference.account_id == acct.id,
        m.PlanOrderReference.ticket == row.ticket,
        m.PlanOrderReference.symbol == row.symbol,
        m.PlanOrderReference.opened == row.opened,
    ))) if row.opened else []
    plans = {plan.id: plan for plan in db.scalars(select(m.Plan).where(
        m.Plan.account_id == acct.id,
        m.Plan.id.in_({ref.plan_id for ref in references} or {""}))) }
    return {
        **public(row, acct),
        "position": describe(index, position) if position else None,
        "chart": chart_facts(db, acct, row, references, q.replay_source, q.replay_zone) if row.kind == "closed" else None,
        "plan_references": [{"plan_id": ref.plan_id, "step_id": ref.step_id,
                             "relation": ref.relation, "evidence_kind": ref.evidence_kind,
                             "evidence_id": ref.evidence_id,
                             "title": (db.get(m.Revision, (ref.plan_id,
                                 plans[ref.plan_id].approved_version or plans[ref.plan_id].version)).spec or {}).get("title")}
                            for ref in references if ref.plan_id in plans],
        "evidence": [
            {"source": e.source, "locator": e.locator, "facts": e.facts} for e in evidence
        ],
    }


def realized_history(db, acct, q):
    days = defaultdict(Decimal)
    account_ids = [item.id for item in acct] if isinstance(acct, (list, tuple)) else [acct.id]
    for ended, facts in db.execute(
        select(m.ArchiveOrder.ended, m.ArchiveOrder.facts).where(
            m.ArchiveOrder.account_id.in_(account_ids),
            m.ArchiveOrder.kind == "closed",
            m.ArchiveOrder.ended.is_not(None),
        )
    ):
        if facts.get("profit") is not None:
            days[date.fromisoformat(ended[:10])] += Decimal(facts["profit"])
    years = sorted({d.year for d in days}, reverse=True)
    if not days:
        return dict(series="realized_pl", years=[], items=[], start=0, end=0)
    last = max(days)
    if q.period == "year":
        year = q.year or last.year
        start = date(year, 1, 1)
        end = min(date(year, 12, 31), last)
    elif q.period in ("3m", "6m"):
        index = last.year * 12 + last.month - 1 - int(q.period[:-1])
        year, month = divmod(index, 12)
        start = date(year, month + 1, min(last.day, monthrange(year, month + 1)[1]))
        end = last
    else:
        end = last
        start = end - timedelta(days=int(q.period) - 1)
    start = max(start, min(days))
    total = sum((v for d, v in days.items() if d < start), Decimal(0))
    points = []
    day = start

    def day_ms(d):
        return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)

    while day <= end:
        total += days.get(day, 0)
        points.append(
            dict(
                day=day_ms(day),
                as_of=day_ms(day),
                source="workbook",
                realized_pl=str(total),
                equity=None,
                real_equity=None,
                reason=None,
            )
        )
        day += timedelta(days=1)
    return dict(
        series="realized_pl",
        time_basis="broker_date",
        fees="source_pl",
        currency="USD" if isinstance(acct, (list, tuple)) else acct.identity.get("currency") or None,
        start=day_ms(start),
        end=day_ms(end),
        years=years,
        items=points,
    )


def _entry_sources(db, acct, row, references):
    # Resolve the immutable execution revision, never a transferred plan's current spec.
    bindings = set()
    for ref in references:
        if ref.relation != "opened_by_plan":
            continue
        event = db.get(m.Event, ref.evidence_id)
        if not event or event.account_id != acct.id or not event.command_id:
            continue
        cmd = db.get(m.Command, event.command_id)
        if (not cmd or cmd.account_id != acct.id or cmd.plan_id != ref.plan_id
                or cmd.step_id != ref.step_id or cmd.payload.get("action") != "open"
                or cmd.payload.get("symbol") != row.symbol):
            continue
        revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
        for step in revision.spec.get("steps", []) if revision else []:
            if step.get("id") != cmd.step_id:
                continue
            condition = step.get("condition") or {}
            source = condition.get("signal") or condition.get("capture") or {}
            if source.get("composite_id") and source.get("revision_id"):
                bindings.add((source["composite_id"], source["revision_id"]))
    return bindings


def chart_facts(db, acct, row, references=(), replay_source=None, replay_zone=None):
    from ..storage import Instrument, MarketComposite, CompositeRevision, MarketDataset, RealtimeMapping
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    # Managed IDs such as EURUSD can remain after their feed has been retired.
    # The same display symbol's current composite uses its full MWC identity.
    composites = list(
        db.execute(
            select(MarketComposite, Instrument)
            .join(Instrument, Instrument.id == MarketComposite.instrument_id)
            .where(
                func.upper(func.replace(func.replace(Instrument.symbol, "_", ""), "/", "")) == row.symbol,
                MarketComposite.permission_scope == "workspace:default",
                MarketComposite.active_revision_id.is_not(None),
            )
        )
    )
    options = []
    defaults = []
    bindings = _entry_sources(db, acct, row, references)
    terminal = []
    preference = None
    identity = None
    if not bindings and acct.identity.get("environment") in {"demo", "live"}:
        from ..mt4_continuation import identity_for
        from ..storage import Preference
        from .domain import digest
        identity = identity_for(acct.id, acct.identity, row.symbol)
        preference = db.get(Preference, "oms.market.binding." + digest([acct.id, acct.identity, row.symbol]))
    for composite, item in composites:
        active = db.get(CompositeRevision, composite.active_revision_id)
        mapping = db.get(RealtimeMapping, active.mapping_id if active else composite.mapping_id)
        target = db.get(MarketDataset, mapping.target_dataset_id) if mapping else None
        feed = target.identity.get("source") if target else None
        if composite.id.startswith("mt4-btc:"):
            continue
        if feed == "mt4" and not any(cid == composite.id for cid, _ in bindings):
            # Do not let temporary feed readiness change a historical mapping.
            if not identity or not active or active.rules.get("aggregation_calendar") != "ny17":
                continue
            if preference:
                if (preference.value.get("composite") != composite.id
                        or preference.value.get("mapping") != active.mapping_id
                        or target.identity.get("account_scope") != identity.account_scope
                        or target.identity.get("provider_symbol") != row.symbol):
                    continue
            elif target.id != identity.key:
                continue
            terminal.append(composite.id)
        options.append({"id": composite.id, "label": f"{item.label} · {item.calendar} · {feed or item.source} · {composite.id[:8]}"})
        if feed and (active.rules if active else composite.rules).get("aggregation_calendar") in ("ny17", "utc"):
            defaults.append(composite.id)
    facts = {}
    chosen = None
    if len(bindings) == 1:
        chosen, revision_id = next(iter(bindings))
        revision = db.get(CompositeRevision, revision_id)
        if not revision or revision.composite_id != chosen:
            return {"reason": "入场行情版本不可用"}
        facts["revision_id"] = revision_id
    elif bindings:
        return {"reason": "入场行情版本存在冲突，无法唯一定位"}
    elif preference and not terminal:
        return {"reason": "账户指定的复盘行情已不可用"}
    elif len(terminal) == 1:
        chosen = terminal[0]
    elif not terminal and len(defaults) == 1:
        chosen = defaults[0]
    elif len(options) == 1:
        chosen = options[0]["id"]
    elif options:
        facts["options"] = sorted(options, key=lambda o: o["label"])
        chosen = replay_source
    if composites:
        if not options:
            return {"reason": "没有可核对的自建行情"}
        if chosen and not any(o["id"] == chosen for o in options):
            return {"reason": "所选行情不属于该品种或已不可用"}
        if chosen:
            composite, instrument = next(pair for pair in composites if pair[0].id == chosen)
            ticker = "MWC:" + chosen
            facts.setdefault("revision_id", composite.active_revision_id)
    else:
        instrument = db.get(Instrument, row.symbol)
        if bindings or not instrument or not instrument.enabled or instrument.symbol.upper() != row.symbol:
            return {"reason": "没有可核对的品种行情"}
        ticker = instrument.id
    if not row.opened or not row.ended:
        return {"reason": "订单开平时间不完整"}

    zone_name = acct.identity.get("archive_timezone")
    try:
        zone = ZoneInfo(zone_name or "")
    except (ValueError, ZoneInfoNotFoundError, TypeError):
        facts["needs_zone"] = True
        try:
            zone_name = replay_zone
            zone = ZoneInfo(zone_name or "")
        except (ValueError, ZoneInfoNotFoundError, TypeError):
            return {**facts, "reason": "请核实券商时区后复盘"}
    if composites and not chosen:
        return {**facts, "reason": "请选择复盘行情"}

    def ms(stamp):
        try:
            native = datetime.fromisoformat(stamp)
        except ValueError:
            return None
        if native.tzinfo is not None:
            return int(native.timestamp() * 1000)
        dt = native.replace(tzinfo=zone)
        if dt.utcoffset() != dt.replace(fold=1).utcoffset():
            return None
        return int(dt.timestamp() * 1000)

    start, end = ms(row.opened), ms(row.ended)
    if start is None or end is None or end < start:
        return {**facts, "reason": "开平时间无法唯一定位"}
    return {
        **facts,
        "symbol": ticker,
        "source": instrument.source,
        "open_ms": start,
        "close_ms": end,
        "timezone": zone_name,
    }
