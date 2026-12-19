"""Read-only monthly performance from retained account facts, never from UI pages."""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select

from ..storage import now_ms
from . import models as m
from .archive_query import net, public

UTC = timezone.utc
HOUR = 3_600_000


def decimal(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def zone(acct):
    try:
        return ZoneInfo(acct.identity["archive_timezone"])
    except (KeyError, ValueError, ZoneInfoNotFoundError):
        return None


def instant(stamp, tz):
    if not stamp or not tz:
        return None
    try:
        native = datetime.fromisoformat(stamp)
        dt = native.replace(tzinfo=tz)
        # Do not silently choose one side of an ambiguous/nonexistent DST time.
        if dt.utcoffset() != dt.replace(fold=1).utcoffset():
            return None
        if dt.astimezone(UTC).astimezone(tz).replace(tzinfo=None) != native:
            return None
        return int(dt.timestamp() * 1000)
    except ValueError:
        return None


def bounds(year, month):
    start = int(datetime(year, month, 1, tzinfo=UTC).timestamp() * 1000)
    end = int(datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=UTC).timestamp() * 1000)
    return start, end


def month_number(stamp, tz):
    at = instant(stamp, tz)
    if at is not None:
        d = datetime.fromtimestamp(at / 1000, UTC)
        return d.year, d.month
    if not tz and stamp:
        try:
            d = datetime.fromisoformat(stamp)
            return d.year, d.month
        except ValueError:
            pass
    return None


def facts(db, acct):
    rows = list(db.scalars(select(m.ArchiveOrder).where(m.ArchiveOrder.account_id == acct.id)))
    # Closed legs supersede the corresponding terminal position observation.
    closed = {(r.ticket, r.symbol) for r in rows if r.kind == "closed"}
    return [r for r in rows if r.kind != "position" or (r.ticket, r.symbol) not in closed]


def history(db, acct, q):
    now = now_ms()
    tz = zone(acct)
    order = m.ArchiveOrder
    hour = m.EquityHour
    dates = db.execute(select(order.kind, order.opened, order.ended).where(order.account_id == acct.id))
    years, recorded, unknown_dates = set(), set(), 0
    for kind, opened, ended in dates:
        left, right = month_number(opened, tz), month_number(ended, tz)
        if period := (right if ended else left):
            years.add(period[0])
        recorded.update(p for p in (left, right) if p)
        unknown_dates += kind == "closed" and right is None

    at = func.coalesce(hour.captured_at, hour.hour)
    valid = (hour.account_id == acct.id, hour.equity.is_not(None))
    if db.get_bind().dialect.name == "postgresql":
        month_key = func.to_char(func.timezone("UTC", func.to_timestamp(at / 1000.0)), "YYYY-MM")
    else:
        month_key = func.strftime("%Y-%m", at / 1000.0, "unixepoch")
    for key in db.scalars(select(month_key).where(*valid, at <= now).distinct()):
        y, month = map(int, key.split("-"))
        years.add(y)
        recorded.add((y, month))
    current_year = datetime.fromtimestamp(now / 1000, UTC).year
    year = q.year or (
        max(years) if acct.identity.get("environment") == "archived" and years else current_year
    )
    years.add(year)
    start, end = bounds(year, 1)[0], bounds(year, 12)[1]
    readings = [(t, h) for t, h in db.execute(select(at, hour).where(
        *valid, hour.hour.between(start - 2 * HOUR, end), at.between(start - HOUR, end)
    ).order_by(at, hour.hour))]
    # Broker-native timestamps may straddle either UTC year boundary.
    rows = list(db.scalars(select(order).where(order.account_id == acct.id,
        (order.kind == "cash") | ((order.kind == "closed") &
        (order.ended >= f"{year - 1:04d}-12-30") & (order.ended < f"{year + 1:04d}-01-03")))))
    closed_by_month = {}
    for row in rows:
        if row.kind == "closed":
            closed_by_month.setdefault(month_number(row.ended, tz), []).append(row)
    flows = [(instant(r.ended, tz), decimal(r.facts.get("amount"))) for r in rows if r.kind == "cash"]

    def boundary(at):
        candidates = [(t, h) for t, h in readings if t <= at and at - t <= HOUR]
        if not candidates:
            return None
        t, h = candidates[-1]
        if h.currency != acct.identity.get("currency") or decimal(h.equity) is None:
            return None
        return t, h

    first_record = min(recorded) if recorded else None
    last_record = max(recorded) if recorded else None
    archived = acct.identity.get("environment") == "archived"
    months = []
    for month in range(1, 13):
        start, end = bounds(year, month)
        future = start > now
        closed = closed_by_month.get((year, month), [])
        amounts = [net(r) for r in closed]
        unknown = sum(v is None for v, _ in amounts)
        original = any(source for _, source in amounts)
        realized = sum((v for v, _ in amounts if v is not None), Decimal(0))
        # Undated closed trades cannot be silently assigned zero in a month.
        covered = (
            first_record is not None
            and (year, month) >= first_record
            and (not archived or (year, month) <= last_record)
        )
        realized_ok = covered and not unknown and not unknown_dates
        left = boundary(start)
        right = (
            boundary(end)
            if end <= now
            else next(((t, h) for t, h in reversed(readings) if start <= t <= now), None)
        )
        if right and right[1].currency != acct.identity.get("currency"):
            right = None
        value = None
        reason = "缺少月初或月末权益估值"
        estimated = False
        as_of = None
        if not tz:
            reason = "券商时区未核实，暂不能对齐权益和资金流水"
        elif left and right and right[0] > left[0]:
            # Missing/ambiguous cash dates or amounts invalidate the subtraction.
            if any(t is None or v is None for t, v in flows):
                reason = "资金流水日期或金额不完整"
            else:
                delta = sum(
                    (
                        v
                        for t, v in flows
                        if (t > left[0] if left[1].captured_at is not None else t >= left[0])
                        and (t <= right[0] if right[1].captured_at is not None else t < right[0])
                    ),
                    Decimal(0),
                )
                # Backfill stores equity only after reconciling its broker ledger;
                # observed captures require a reconciled balance basis too.
                risk = acct.snapshot.get("equity_risk", {})
                if right[1].captured_at is not None and not risk.get("basis_ready"):
                    reason = "资金流水尚未与账户余额核对"
                else:
                    value = decimal(right[1].equity) - decimal(left[1].equity) - delta
                    estimated = (
                        left[1].captured_at is None
                        or right[1].captured_at is None
                        or left[0] != start
                        or (end <= now and right[0] != end)
                    )
                    as_of = right[0]
                    reason = None
        months.append(
            dict(
                month=month,
                future=future,
                realized=None if future or not realized_ok else format(realized, ".10f"),
                realized_known=format(realized, ".10f"),
                unknown_count=unknown + unknown_dates,
                source_pl=original,
                equity=None if future or value is None else format(value, ".10f"),
                estimated=estimated,
                reason=reason,
                count=len(closed),
                as_of=as_of,
            )
        )
    return dict(
        year=year,
        years=sorted(years, reverse=True),
        currency=acct.identity.get("currency"),
        time_basis="utc" if tz else "broker_native",
        as_of=now,
        months=months,
    )


def archived_history(db, accounts, q):
    """Combined realized P&L by the original stored broker date."""
    account_ids = [acct.id for acct in accounts]
    current = datetime.fromtimestamp(now_ms() / 1000, UTC)
    amounts, counts, unknown, source_pl = {}, {}, {}, {}
    years = set()
    for row in db.scalars(select(m.ArchiveOrder).where(
            m.ArchiveOrder.account_id.in_(account_ids), m.ArchiveOrder.kind == "closed")):
        stamp = row.ended or ""
        try:
            year, month = int(stamp[:4]), int(stamp[5:7])
            if not 1 <= month <= 12:
                continue
        except (ValueError, TypeError):
            continue
        years.add(year)
        key = year, month
        counts[key] = counts.get(key, 0) + 1
        value, from_source_pl = net(row)
        if from_source_pl:
            source_pl[key] = source_pl.get(key, 0) + 1
        if value is None:
            unknown[key] = unknown.get(key, 0) + 1
        else:
            amounts[key] = amounts.get(key, Decimal(0)) + value
    year = q.year or (max(years) if years else current.year)
    years.add(year)
    months = []
    for month in range(1, 13):
        key = year, month
        future = key > (current.year, current.month)
        months.append(dict(
            month=month, future=future, equity=None,
            realized=None if future or (unknown.get(key) and not amounts.get(key))
                else format(amounts.get(key, Decimal(0)), ".10f"),
            realized_known=format(amounts.get(key, Decimal(0)), ".10f"),
            estimated=False, reason=None, source_pl=source_pl.get(key, 0) > 0,
            count=counts.get(key, 0), unknown_count=unknown.get(key, 0), as_of=None,
        ))
    return dict(year=year, years=sorted(years, reverse=True),
                currency=accounts[0].identity.get("currency") if accounts else None,
                time_basis="broker_native", as_of=now_ms(), months=months)


def archived_orders(db, accounts, q):
    account_ids = [acct.id for acct in accounts]
    start = f"{q.year:04d}-{q.month:02d}-01"
    end = f"{q.year + (q.month == 12):04d}-{q.month % 12 + 1:02d}-01"
    query = select(m.ArchiveOrder).where(m.ArchiveOrder.account_id.in_(account_ids))
    if q.mode == "realized":
        query = query.where(m.ArchiveOrder.kind == "closed", m.ArchiveOrder.ended >= start,
                            m.ArchiveOrder.ended < end)
    else:
        query = query.where(m.ArchiveOrder.kind.in_(("closed", "position")),
            m.ArchiveOrder.opened < end,
            (m.ArchiveOrder.ended.is_(None) | (m.ArchiveOrder.ended >= start)))
    rows = list(db.scalars(query.order_by(
        func.coalesce(m.ArchiveOrder.ended, m.ArchiveOrder.opened, "").desc(),
        m.ArchiveOrder.id.desc(), m.ArchiveOrder.account_id.desc()).offset(q.cursor).limit(q.limit + 1)))
    chunk = rows[:q.limit]
    account_map = {acct.id: acct for acct in accounts}
    return dict(items=[{**public(row, account_map[row.account_id]), "monthly_related": True}
                       for row in chunk],
                next_cursor=str(q.cursor + q.limit) if len(rows) > q.limit else None,
                time_basis="broker_native")


def orders(db, acct, q):
    """Related orders, with UTC month membership where broker timezone is verified."""
    tz = zone(acct)
    start, end = bounds(q.year, q.month)
    rows = facts(db, acct)

    def matches(r):
        if q.mode == "realized":
            return r.kind == "closed" and month_number(r.ended, tz) == (q.year, q.month)
        if r.kind not in ("closed", "position") or not tz:
            return False
        opened, ended = instant(r.opened, tz), instant(r.ended, tz)
        return (
            opened is not None
            and opened < end
            and (ended is not None and ended >= start or r.kind == "position" and ended is None)
        )

    selected = sorted(
        (r for r in rows if matches(r)),
        key=lambda r: (r.ended or r.opened or "", r.id),
        reverse=True,
    )
    chunk = selected[q.cursor : q.cursor + q.limit]
    next_cursor = str(q.cursor + q.limit) if len(selected) > q.cursor + q.limit else None
    return dict(
        items=[{**public(r, acct), "monthly_related": True} for r in chunk],
        next_cursor=next_cursor,
        time_basis="utc" if tz else "broker_native",
    )
