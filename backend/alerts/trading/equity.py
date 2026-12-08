"""Stop scenarios use deposit-currency tick values from the same broker capture."""

from datetime import datetime, timezone, timedelta
from decimal import Decimal

from sqlalchemy import select

from ..storage import now_ms
from . import models as m
from .domain import FRESH_MS, fail

D = Decimal
HOUR = 3_600_000
YEAR_ZONE = timezone(timedelta(hours=8))


def calendar_year(at):
    return datetime.fromtimestamp(at / 1000, YEAR_ZONE).year


def drawdown(real, peak):
    if real is not None and peak is not None and D(peak) > 0:
        return (real - D(peak)) * 100 / D(peak)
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


def observe(db, acct, snap):
    at = snap["captured_at"]
    year = calendar_year(at)
    row = db.get(m.EquityYear, (acct.id, year))
    valid = snap["broker_online"] and snap["ea_online"] and snap["complete"] and not snap["errors"]
    real, reason = scenario(snap, at)
    equity = D(snap["equity"])
    flows = snap.get("cash_operations")
    cash = {op["ticket"]: op["amount"] for op in flows or []}
    flow_ready = flows is not None and bool(snap.get("broker_clock"))
    if valid and flow_ready:
        if row is None:
            previous = db.scalar(select(m.EquityYear).where(m.EquityYear.account_id == acct.id,
                m.EquityYear.year < year).order_by(m.EquityYear.year.desc()).limit(1))
            row = m.EquityYear(account_id=acct.id, year=year, started_at=at, peak_at=at,
                peak=str(equity), adjusted_peak=str(equity), paused=bool(previous and previous.paused),
                paused_at=previous.paused_at if previous and previous.paused else None,
                cash_seen=cash, broker_start=snap.get("broker_clock"))
            db.add(row)
        else:
            changes = {op["ticket"]: op["amount"] for op in flows
                       if op["broker_time"] >= row.broker_start and row.cash_seen.get(op["ticket"]) != op["amount"]}
            if changes:
                delta = sum(D(v) - D(row.cash_seen.get(k, "0")) for k, v in changes.items())
                # Keep the pre-transfer percentage drawdown through a pure cash movement.
                before_flow = equity - delta
                if before_flow > 0 and equity > 0:
                    row.adjusted_peak = format(D(row.adjusted_peak) * equity / before_flow, "f")
                else:
                    row.peak, row.adjusted_peak, row.peak_at = str(equity), str(equity), at
                row.cash_seen = {**row.cash_seen, **changes}
        if equity > D(row.adjusted_peak):
            row.peak, row.adjusted_peak, row.peak_at = str(equity), str(equity), at
        pct = drawdown(real, row.adjusted_peak)
        if pct is not None and pct < -15 and not row.paused:
            from .service import event
            row.paused, row.paused_at = True, at
            event(db, acct, "equity_entries_paused", {"year": year, "percent": str(pct)})
    previous_hour = acct.snapshot.get("equity_risk", {}).get("hour")
    hour = at // HOUR * HOUR
    if previous_hour != hour or not acct.snapshot.get("equity_risk", {}).get("hour_complete"):
        record_hour(db, acct, at, snap=snap if valid else None, real=real, reason=reason)
    snap["equity_risk"] = {
        "basis_ready": flow_ready and valid, "year": year, "started_at": row.started_at if row else None, "peak_at": row.peak_at if row else None,
        "peak": row.peak if row else None, "adjusted_peak": row.adjusted_peak if row else None,
        "paused": bool(row and row.paused), "paused_at": row.paused_at if row else None, "hour": hour,
        "hour_complete": real is not None or (previous_hour == hour and acct.snapshot["equity_risk"].get("hour_complete")),
    }


def view(acct, at):
    snap = acct.snapshot
    state = snap.get("equity_risk", {})
    real, reason = scenario(snap, at)
    peak = state.get("adjusted_peak")
    pct = drawdown(real, peak) if state.get("basis_ready") else None
    return {**{k: state.get(k) for k in ("year", "started_at", "peak_at", "peak", "adjusted_peak", "paused", "paused_at")},
            "hour_complete": bool(state.get("hour_complete")),
            "basis_reason": None if state.get("basis_ready") else "等待券商资金流水",
            "real_equity": format(real, "f") if real is not None else None,
            "percent": format(pct, "f") if pct is not None else None, "band": band(pct), "reason": reason}


def check_change(acct, intent, ticket, reference, rule, at):
    snap = acct.snapshot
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
    state = snap.get("equity_risk", {})
    if snap.get("cash_operations") is None or state.get("basis_ready") is False:
        fail("EQUITY_BASIS_PENDING", "等待券商资金流水核对年度基准")
    if state.get("paused"):
        fail("EQUITY_PAUSED", "年度回撤已触发暂停开仓，可撤单、减仓或收紧止损")
    real, reason = scenario(snap, at)
    if real is None:
        fail("ACCOUNT_RISK_UNKNOWN", reason)
    peak = state.get("adjusted_peak") or snap["equity"]
    projected = real + change * lots * D(rule["tick_value"]) / D(rule["tick_size"])
    pct = drawdown(projected, peak)
    if pct is None:
        fail("ACCOUNT_RISK_UNKNOWN", "年度权益基准待核对")
    if pct < -15:
        fail("EQUITY_LIMIT", f"预计较年度高点 {pct:.3f}%，超过 15% 暂停线")


def resume(db, acct, q):
    risk = view(acct, now_ms())
    if not risk["paused"]:
        return risk
    if q.paused_at != risk["paused_at"]:
        fail("VERSION_CONFLICT", "暂停状态已变化，请重新查看账户")
    if risk["percent"] is None or D(risk["percent"]) < -15:
        fail("EQUITY_LIMIT", "需要新鲜完整快照且回撤回到 15% 以内")
    row = db.get(m.EquityYear, (acct.id, risk["year"]))
    row.paused = False
    acct.snapshot = {**acct.snapshot, "equity_risk": {**acct.snapshot["equity_risk"], "paused": False}}
    from .service import event
    event(db, acct, "equity_entries_resumed", {"year": row.year})
    return view(acct, now_ms())


def history(db, acct, q):
    end = now_ms()
    year = q.year or calendar_year(end)
    if q.period == "year":
        start = int(datetime(year, 1, 1, tzinfo=YEAR_ZONE).timestamp() * 1000)
        end = min(end, int(datetime(year + 1, 1, 1, tzinfo=YEAR_ZONE).timestamp() * 1000) - 1)
    else:
        start = end // HOUR * HOUR - (int(q.period) * 24 - 1) * HOUR
    rows = db.scalars(select(m.EquityHour).where(m.EquityHour.account_id == acct.id,
        m.EquityHour.hour >= start - 167 * HOUR, m.EquityHour.hour <= end).order_by(m.EquityHour.hour))
    annual = db.get(m.EquityYear, (acct.id, year)) if q.period == "year" else None
    return {"start": start, "end": end,
        "annual": {k: getattr(annual, k) for k in ("year", "started_at", "peak_at", "peak", "adjusted_peak")} if annual else None,
        "years": list(db.scalars(select(m.EquityYear.year)
        .where(m.EquityYear.account_id == acct.id).order_by(m.EquityYear.year.desc()))),
        "items": [{k: getattr(r, k) for k in ("hour", "captured_at", "currency", "equity", "real_equity",
                                               "balance", "free_margin", "reason")} for r in rows]}
