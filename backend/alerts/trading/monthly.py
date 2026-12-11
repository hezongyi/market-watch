"""Read-only monthly performance from retained account facts, never from UI pages."""

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select

from ..storage import now_ms
from . import models as m
from .archive_query import public

UTC = timezone.utc
HOUR = 3_600_000


def decimal(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def net(row):
    facts = row.facts
    if facts.get("net") is not None:
        return decimal(facts["net"]), False
    if "workbook" in facts.get("sources", []) and not any(
        s in facts.get("sources", []) for s in ("bridge", "statement")
    ):
        return decimal(facts.get("profit")), True  # Original PL, not invented missing fees.
    fields = [decimal(facts.get(k)) for k in ("profit", "commission", "swap")]
    if "statement" in facts.get("sources", []):
        fields.append(decimal(facts.get("tax")))
    return (sum(fields, Decimal(0)), False) if all(v is not None for v in fields) else (None, False)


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
    rows = facts(db, acct)
    hours = list(
        db.scalars(
            select(m.EquityHour)
            .where(m.EquityHour.account_id == acct.id, m.EquityHour.equity.is_not(None))
            .order_by(m.EquityHour.hour)
        )
    )
    # Backfills are closing valuations at the boundary, observations use their real capture time.
    readings = sorted(
        [(h.captured_at if h.captured_at is not None else h.hour, h) for h in hours],
        key=lambda x: x[0],
    )
    years = {p[0] for r in rows for p in [month_number(r.ended or r.opened, tz)] if p}
    years.update(datetime.fromtimestamp(at / 1000, UTC).year for at, _ in readings if at <= now)
    current_year = datetime.fromtimestamp(now / 1000, UTC).year
    year = q.year or (
        max(years) if acct.identity.get("environment") == "archived" and years else current_year
    )
    years.add(year)

    def boundary(at):
        candidates = [(t, h) for t, h in readings if t <= at and at - t <= HOUR]
        if not candidates:
            return None
        t, h = candidates[-1]
        if h.currency != acct.identity.get("currency") or decimal(h.equity) is None:
            return None
        return t, h

    recorded = [
        p for r in rows for p in (month_number(r.opened, tz), month_number(r.ended, tz)) if p
    ]
    recorded.extend(
        (datetime.fromtimestamp(t / 1000, UTC).year, datetime.fromtimestamp(t / 1000, UTC).month)
        for t, _ in readings
        if t <= now
    )
    first_record = min(recorded) if recorded else None
    last_record = max(recorded) if recorded else None
    archived = acct.identity.get("environment") == "archived"
    months = []
    unknown_dates = sum(r.kind == "closed" and month_number(r.ended, tz) is None for r in rows)
    for month in range(1, 13):
        start, end = bounds(year, month)
        future = start > now
        closed = [
            r for r in rows if r.kind == "closed" and month_number(r.ended, tz) == (year, month)
        ]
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
            cash = [r for r in rows if r.kind == "cash"]
            flows = [(instant(r.ended, tz), decimal(r.facts.get("amount"))) for r in cash]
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
