"""Stop scenarios use deposit-currency tick values from the same broker capture."""

from calendar import monthrange
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import or_, select

from ..storage import Preference, now_ms
from . import models as m
from .domain import FRESH_MS, fail

D = Decimal
HOUR = 3_600_000
DAY = 24 * HOUR
YEAR_ZONE = timezone(timedelta(hours=8))
HISTORY_FIELDS = ("hour", "captured_at", "currency", "equity", "real_equity", "balance", "free_margin", "reason")


def calendar_year(at):
    return datetime.fromtimestamp(at / 1000, YEAR_ZONE).year


def drawdown(real, peak):
    if real is not None and peak is not None and D(peak) > 0:
        # Remove only Decimal division noise after capital scaling. Display rounds separately.
        value = (real - D(peak)) * 100 / D(peak)
        return round(value, 12) if abs(value) < 1_000_000 else value
    return None


def band(percent):
    if percent is None:
        return "unknown"
    if percent < -15:
        return "limit"
    if percent <= -10:
        return "warning"
    return "watch" if percent <= -5 else "normal"


def scenario(snap, at):
    if not 0 <= at - snap.get("captured_at", 0) <= FRESH_MS:
        return None, "快照过期"
    if not (snap.get("complete") and snap.get("ea_online") and snap.get("broker_online")) or snap.get("errors"):
        return None, "等待完整券商快照"
    total = D(snap["equity"])
    rules = {r["symbol"]: r for r in snap["instruments"]}
    for row in snap["orders"]:
        symbol, side = row["symbol"], row["order_type"]
        sl, rule = D(row["sl"]), rules.get(symbol)
        if sl <= 0:
            return None, f"#{row['ticket']} 缺少止损"
        mark = row.get("valuation")
        rule = mark or rule
        if not rule or D(rule["tick_size"]) <= 0 or D(rule["tick_value"]) <= 0 or D(row["lots"]) <= 0 or row["status"] not in {"position", "pending"}:
            return None, f"{symbol} 合约或订单待核对"
        buy = side.startswith("buy")
        if row["status"] == "position":
            quote = mark or snap["quotes"].get(symbol)
            if not quote or not 0 < D(quote["bid"]) <= D(quote["ask"]) or not 0 <= at - quote["observed_at"] <= FRESH_MS:
                return None, f"{symbol} 报价过期"
            reference = D(quote["bid" if buy else "ask"])
        else:
            reference = D(row["open_price"])
        total += (sl - reference) * (1 if buy else -1) * D(row["lots"]) * D(rule["tick_value"]) / D(rule["tick_size"])
    return total, None


def record_hour(db, acct, at, *, snap=None, real=None, reason="该小时未收到有效快照"):
    hour = at // HOUR * HOUR
    row = db.get(m.EquityHour, (acct.id, hour))
    if row is None:
        row = m.EquityHour(account_id=acct.id, hour=hour, currency=acct.identity["currency"])
        db.add(row)
    elif row.real_equity is not None or (row.captured_at is not None and real is None):
        return
    row.reason = reason
    if snap:
        row.captured_at = snap["captured_at"]
        row.real_equity = format(real, "f") if real is not None else None
        row.balance, row.equity, row.free_margin = (snap[k] for k in ("balance", "equity", "free_margin"))


def settlement(db, acct, snap):
    """Wait for balance and broker history to agree, in either arrival order."""
    if (snap.get("cash_operations") is None or not snap.get("broker_clock")
            or snap.get("closed_net") is None or snap.get("broker_credit") is None):
        return "等待券商资金流水"
    capital = D(snap["balance"]) + D(snap["broker_credit"])
    ledger = D(snap["closed_net"]) + sum(D(op["amount"]) for op in snap["cash_operations"])
    # A constant offset supports a terminal whose loaded history starts after inception.
    key = "trading.equity.ledger:" + acct.id
    anchor = db.get(Preference, key)
    offset = capital - ledger
    if not anchor:
        db.add(Preference(key=key, value={"offset": format(offset, "f")}))
    elif abs(offset - D(anchor.value["offset"])) >= D("0.01"):
        return "资金变动待券商流水核对"
    return None


def apply_cash(db, acct, row, previous, flows, equity, at):
    # A transfer during a disconnect or at New Year still belongs to the account.
    ledger = previous or row
    changes = {op["ticket"]: op["amount"] for op in flows if op["broker_time"] >= ledger.broker_start
               and ledger.cash_seen.get(op["ticket"]) != op["amount"]}
    if not changes:
        return
    delta = sum(D(v) - D(ledger.cash_seen.get(k, "0")) for k, v in changes.items())
    row.cash_seen = {**ledger.cash_seen, **changes}
    before_flow = equity - delta
    for annual in db.scalars(select(m.EquityYear).where(m.EquityYear.account_id == acct.id)):
        if previous and annual.year == row.year:
            continue  # Its first observation is already on the post-transfer capital basis.
        if before_flow > 0 and equity > 0:
            annual.adjusted_peak = format(D(annual.adjusted_peak) * equity / before_flow, "f")
        elif annual.year == row.year:
            annual.peak, annual.adjusted_peak, annual.peak_at = str(equity), str(equity), at
        else:
            annual.adjusted_peak = "0"  # A fully withdrawn historical capital base cannot be scaled.


def observe(db, acct, snap):
    at = snap["captured_at"]
    year = calendar_year(at)
    row = db.get(m.EquityYear, (acct.id, year))
    valid = snap["broker_online"] and snap["ea_online"] and snap["complete"] and not snap["errors"]
    real, reason = scenario(snap, at)
    equity = D(snap["equity"])
    flows = snap.get("cash_operations")
    basis_reason = settlement(db, acct, snap) if valid else "等待完整券商快照"
    flow_ready = basis_reason is None
    if valid and flow_ready:
        previous = None
        if row is None:
            previous = db.scalar(select(m.EquityYear).where(m.EquityYear.account_id == acct.id,
                m.EquityYear.year < year).order_by(m.EquityYear.year.desc()).limit(1))
            row = m.EquityYear(account_id=acct.id, year=year, started_at=at, peak_at=at,
                peak=str(equity), adjusted_peak=str(equity), paused=bool(previous and previous.paused),
                paused_at=previous.paused_at if previous and previous.paused else None,
                cash_seen=previous.cash_seen if previous else {op["ticket"]: op["amount"] for op in flows},
                broker_start=previous.broker_start if previous else snap["broker_clock"])
            db.add(row)
        apply_cash(db, acct, row, previous, flows, equity, at)
        if equity > D(row.adjusted_peak):
            row.peak, row.adjusted_peak, row.peak_at = str(equity), str(equity), at
    pref = db.get(Preference, "trading.equity.year:" + acct.id)
    fixed = pref.value["year"] if pref else None
    baseline = db.get(m.EquityYear, (acct.id, fixed)) if fixed and fixed != year else row
    if row and baseline and valid and flow_ready:
        pct = drawdown(real, baseline.adjusted_peak)
        if pct is not None and pct < -15 and not row.paused:
            from .service import event
            row.paused, row.paused_at = True, at
            event(db, acct, "equity_entries_paused", {"year": baseline.year, "percent": str(pct)})
    previous_hour = acct.snapshot.get("equity_risk", {}).get("hour")
    hour = at // HOUR * HOUR
    if previous_hour != hour or not acct.snapshot.get("equity_risk", {}).get("hour_complete"):
        record_hour(db, acct, at, snap=snap if valid else None, real=real, reason=reason)
    prior = acct.snapshot.get("equity_risk", {})
    years = prior.get("years")
    if not years or prior.get("calendar_year") != year or (row and year not in years):
        years = list(db.scalars(select(m.EquityYear.year).where(m.EquityYear.account_id == acct.id)
                                .order_by(m.EquityYear.year.desc())))
    snap["equity_risk"] = {
        "basis_reason": basis_reason, "basis_ready": flow_ready and valid, "calendar_year": year, "year": fixed or year, "fixed_year": fixed,
        "years": years, "started_at": baseline.started_at if baseline else None, "peak_at": baseline.peak_at if baseline else None,
        "peak": baseline.peak if baseline else None, "adjusted_peak": baseline.adjusted_peak if baseline else None,
        "paused": bool(row and row.paused), "paused_at": row.paused_at if row else None, "hour": hour,
        "hour_complete": real is not None or (previous_hour == hour and acct.snapshot["equity_risk"].get("hour_complete")),
    }


def view(acct, at):
    snap = acct.snapshot
    state = snap.get("equity_risk", {})
    real, reason = scenario(snap, at)
    peak = state.get("adjusted_peak")
    pct = drawdown(real, peak) if state.get("basis_ready") else None
    return {**{k: state.get(k) for k in ("year", "fixed_year", "calendar_year", "years", "started_at", "peak_at", "peak", "adjusted_peak", "paused", "paused_at")},
            "difference": format(real - D(peak), "f") if real is not None and pct is not None else None,
            "hour_complete": bool(state.get("hour_complete")),
            "basis_reason": state.get("basis_reason") or ("年度高点缺少可比较资金基准" if peak is not None and D(peak) <= 0 else None),
            "real_equity": format(real, "f") if real is not None else None,
            "percent": format(pct, "f") if pct is not None else None, "band": band(pct), "reason": reason}


def check_change(acct, intent, ticket, reference, rule, at):
    buy = (intent.order_type if intent.action == "open" else ticket["order_type"]).startswith("buy")
    sign = 1 if buy else -1
    if intent.action == "modify":
        old_sl = D(ticket["sl"])
        new_sl = D(intent.sl if intent.sl is not None else ticket["sl"])
        if new_sl <= 0:
            fail("STOP_REQUIRED", "必须保留有效止损")
        entry_delta = D(0)
        if ticket["status"] == "pending" and intent.price is not None:
            entry_delta = D(intent.price) - D(ticket["open_price"])
        change = (new_sl - old_sl - entry_delta) * sign
        if old_sl <= 0 or change >= 0:
            return
        lots = D(ticket["lots"])
    else:
        change = (D(intent.sl) - reference) * sign
        lots = D(intent.lots)
    check_projected_loss(acct, -change * lots * D(rule["tick_value"]) / D(rule["tick_size"]), at)


def check_projected_loss(acct, loss, at):
    snap = acct.snapshot
    if snap.get("reconcile_next_snapshot"):
        fail("DEPENDENCY_PENDING", "等待券商更新上一笔指令的账户快照")
    state = snap.get("equity_risk", {})
    if snap.get("cash_operations") is None or state.get("basis_ready") is False:
        fail("EQUITY_BASIS_PENDING", state.get("basis_reason") or "等待券商资金流水核对年度基准")
    if state.get("paused"):
        fail("EQUITY_PAUSED", "年度回撤已触发暂停开仓，可撤单、减仓或收紧止损")
    real, reason = scenario(snap, at)
    if real is None:
        fail("ACCOUNT_RISK_UNKNOWN", reason)
    peak = state.get("adjusted_peak") or snap["equity"]
    projected = real - loss
    pct = drawdown(projected, peak)
    if pct is None:
        fail("ACCOUNT_RISK_UNKNOWN", "年度权益基准待核对")
    if pct < -15:
        fail("EQUITY_LIMIT", f"预计较年度高点 {pct:.3f}%，超过 15% 暂停线")


def set_year(db, acct, q):
    at = now_ms()
    current = view(acct, at)
    if current["fixed_year"] != q.expected_year:
        fail("VERSION_CONFLICT", "参考年度已变更，请刷新后再试")
    if current["reason"] or not acct.snapshot.get("equity_risk", {}).get("basis_ready"):
        fail("NOT_READY", "请等待完整的账户快照和资金流水")
    selected = db.get(m.EquityYear, (acct.id, q.year or calendar_year(at)))
    if selected is None or D(selected.adjusted_peak) <= 0:
        fail("INVALID_ARGUMENT", "该年度缺少可比较的账户权益高点")
    db.merge(Preference(key="trading.equity.year:" + acct.id, value={"year": q.year}))
    db.flush()
    snap = dict(acct.snapshot)
    observe(db, acct, snap)
    acct.snapshot = snap
    from .service import event
    event(db, acct, "equity_reference_changed", {"year": q.year})
    return view(acct, at)


def resume(db, acct, q):
    risk = view(acct, now_ms())
    if not risk["paused"]:
        return risk
    if q.paused_at != risk["paused_at"]:
        fail("VERSION_CONFLICT", "暂停状态已变化，请重新查看账户")
    if risk["percent"] is None or D(risk["percent"]) < -15:
        fail("EQUITY_LIMIT", "需要新鲜完整快照且回撤回到 15% 以内")
    row = db.get(m.EquityYear, (acct.id, calendar_year(acct.snapshot["captured_at"])))
    row.paused = False
    acct.snapshot = {**acct.snapshot, "equity_risk": {**acct.snapshot["equity_risk"], "paused": False}}
    from .service import event
    event(db, acct, "equity_entries_resumed", {"year": row.year})
    return view(acct, now_ms())


def year_start(year, zone):
    return int(datetime(year, 1, 1, tzinfo=zone).timestamp() * 1000)


def daily_years(db, valid_rows, now):
    hour = m.EquityHour
    years = []
    rows = valid_rows.order_by(hour.hour.desc()).limit(1)
    latest = db.execute(rows.where(hour.hour <= now)).first()
    while latest:
        timestamp, captured = latest
        year = datetime.fromtimestamp((captured or timestamp - 1) / 1000, timezone.utc).year
        years.append(year)
        cutoff = year_start(year, timezone.utc)
        # A midnight backfill closes the preceding UTC date.
        latest = db.execute(rows.where(or_(hour.hour < cutoff,
            (hour.hour == cutoff) & hour.captured_at.is_(None)))).first()
    return years


def daily_history(db, acct, start, end, now):
    hour = m.EquityHour
    valid_rows = select(hour.hour, hour.captured_at).where(hour.account_id == acct.id, hour.equity.is_not(None))
    years = daily_years(db, valid_rows, now)
    if start > end:
        return years, []
    # Fetch six preceding days so the first visible day can have a seven-day average.
    earliest = start - 6 * DAY
    rows = db.scalars(select(hour).where(hour.account_id == acct.id, hour.equity.is_not(None),
        hour.hour >= earliest, hour.hour <= min(now, end + 1)).order_by(hour.hour))
    days = {}
    for row in rows:
        observed = row.captured_at is not None
        as_of = row.captured_at if observed else row.hour
        day = ((as_of if observed else as_of - 1) // DAY) * DAY
        if not earliest <= day <= end or (not observed and day in days):
            continue
        days[day] = {**{k: getattr(row, k) for k in HISTORY_FIELDS}, "day": day, "as_of": as_of,
                     "source": "observed" if observed else "estimated"}
    return years, [days[day] for day in sorted(days)]


def history(db, acct, q):
    if acct.identity["environment"] == "archived":
        from .archive_query import realized_history
        return realized_history(db, acct, q)
    now = now_ms()
    daily = q.granularity == "day"
    zone = timezone.utc if daily else YEAR_ZONE
    year = q.year or datetime.fromtimestamp(now / 1000, zone).year
    end = now
    if q.period == "year":
        start = year_start(year, zone)
        end = min(end, year_start(year + 1, zone) - 1)
    elif q.period in {"3m", "6m"}:
        today = datetime.fromtimestamp(now / 1000, zone).date()
        index = today.year * 12 + today.month - 1 - int(q.period[:-1])
        first_year, month_index = divmod(index, 12)
        month = month_index + 1
        first_day = min(today.day, monthrange(first_year, month)[1])
        start = int(datetime(first_year, month, first_day, tzinfo=zone).timestamp() * 1000)
    else:
        interval = DAY if daily else HOUR
        count = int(q.period) * (1 if daily else 24)
        start = end // interval * interval - (count - 1) * interval
    annual = db.get(m.EquityYear, (acct.id, year)) if q.period == "year" else None
    result = {"start": start, "end": end, "annual": {
        k: getattr(annual, k) for k in ("year", "started_at", "peak_at", "peak", "adjusted_peak")} if annual else None}
    if daily:
        years, items = daily_history(db, acct, start, end, now)
        return {**result, "years": years, "items": items}
    rows = db.scalars(select(m.EquityHour).where(m.EquityHour.account_id == acct.id,
        m.EquityHour.hour >= start - 167 * HOUR, m.EquityHour.hour <= end).order_by(m.EquityHour.hour))
    years = list(db.scalars(select(m.EquityYear.year).where(m.EquityYear.account_id == acct.id).order_by(m.EquityYear.year.desc())))
    return {**result, "years": years, "items": [{k: getattr(row, k) for k in HISTORY_FIELDS} for row in rows]}
