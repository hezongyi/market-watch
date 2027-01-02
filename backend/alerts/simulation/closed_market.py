"""Read-only proof of the last closed bar and the next simulated session."""

from .. import storage as st
from ..composite_series import period
from ..domain import Calendar, scheduled_open
from ..trading import managed_exit
from ..trading.broker_sessions import dukascopy, schedule
from ..trading.domain import fail
from ..trading.session_exceptions import DAY, KEY

MINUTE = 60_000


def intervals(db, acct, symbol, at):
    if not dukascopy(acct.identity):
        return []
    entry = db.get(st.Preference, KEY)
    data = entry.value if entry else {}
    if data.get("error") or not 0 <= at - data.get("checked_at", 0) <= DAY + 3600000:
        return []
    return [(a, b) for s, a, b in data.get("windows", []) if s == symbol]


def verify_history(db, signal, bars, at, check):
    if check.get("watch_history"):
        gaps = []
        managed_exit.trend_window(db, signal, bars, signal.points, at, history_gaps=gaps)
        check["history_gaps"] = gaps
    else:
        managed_exit.trend_window(db, signal, bars, signal.points, at)


def window(db, acct, signal, bars, quote, check, at):
    if not bars:
        fail("ANALYSIS_INPUT_PENDING", "等待最新收盘 K 线确认")
    last = bars[-1]["end"]
    check["last_bar_end"] = last
    symbol = check["symbol"]
    breaks = intervals(db, acct, symbol, at)

    calendar = managed_exit.bound_calendar(db, signal)
    snap = acct.snapshot
    session = snap.get("broker_sessions")
    if not schedule(acct.identity, session, symbol, at):
        session = None

    def closed(t):
        if not calendar(t):
            return True
        if session:
            state = schedule(acct.identity, session, symbol, t, project=True)
            if not state["quote"]:
                return True
        return not scheduled_open(st.instant(t), Calendar.NY17, gold=symbol == "XAUUSD") or any(
            left <= t and t + MINUTE <= right for left, right in breaks
        )

    # In a live session use the unmodified trading checks. A stale quote,
    # a disconnected bridge or a permission veto never certifies a closure.
    current = period(at, signal.timeframe, signal.calendar)[0]
    if last > at or at - last > 10 * DAY:
        check["missing_period"] = [last, current]
        fail("ANALYSIS_INPUT_PENDING", "等待最新收盘 K 线确认")
    opening = at
    if closed(at - at % MINUTE):
        opening = at - at % MINUTE
        while closed(opening):
            opening += MINUTE
            if opening - at > 10 * DAY:
                fail("ANALYSIS_INPUT_PENDING", "无法确认下个模拟交易时段")
    if symbol in snap.get("broker_halts", {}) or (
        check.get("market_open") is False and opening == at
    ):
        fail("ANALYSIS_INPUT_PENDING", "无法确认下个模拟交易时段")
    quote_open = opening
    while session and (
        closed(opening)
        or not schedule(acct.identity, session, symbol, opening, project=True)["trade"]
    ):
        opening = opening - opening % MINUTE + MINUTE
        if opening - at > 10 * DAY:
            fail("ANALYSIS_INPUT_PENDING", "无法确认下个模拟交易时段")
    until = period(opening, signal.timeframe, signal.calendar)[0]
    if until > last:
        for left, right in managed_exit.scheduled_bars(db, signal, last, until):
            if any(not closed(t) for t in range(left, right, MINUTE)):
                check["missing_period"] = [left, right]
                fail("ANALYSIS_INPUT_PENDING", "等待最新收盘 K 线确认")
    # Recheck every anchor and internal hole via the formal implementation.
    verify_history(db, signal, bars, last if until > last else at, check)
    if quote["observed_at"] > at:
        fail("ANALYSIS_INPUT_PENDING", "报价时间与检查时刻冲突")
    if quote_open == at and at - quote["observed_at"] > 15000:
        fail("ANALYSIS_INPUT_PENDING", "当前双边报价已过期")
    if quote_open > at:
        # Account for closing auctions within a partially traded H4/D1 bar.
        tail = quote_open - MINUTE
        while tail >= last - 10 * DAY and closed(tail):
            tail -= MINUTE
        if not tail - 4 * MINUTE <= quote["observed_at"] <= tail + MINUTE:
            fail("ANALYSIS_INPUT_PENDING", "缺少休市前可核实的双边报价")
    if opening > at:
        check["simulated_open"] = opening
    if until > last:
        return [last, until]
    return None


def snapshot_window(db, signal, bars, quote, check, at, breaks, *, exits_only=False):
    """Project a frozen quote into the isolated dealer. Never infer a real closure."""
    observed = quote["observed_at"]
    if not 0 < observed <= at:
        fail("ANALYSIS_INPUT_PENDING", "报价时间与检查时刻冲突")
    opening = at
    while not scheduled_open(
        st.instant(opening), Calendar.NY17, gold=check["symbol"] == "XAUUSD"
    ) or any(a <= opening < b for a, b in breaks):
        opening = opening - opening % MINUTE + MINUTE
        if opening - at > 10 * DAY:
            fail("ANALYSIS_INPUT_PENDING", "无法确认下个模拟交易时段")
    gap = None
    if not exits_only:
        if not bars or bars[-1]["end"] > at:
            fail("ANALYSIS_INPUT_PENDING", "等待最新收盘 K 线确认")
        last = bars[-1]["end"]
        check["last_bar_end"] = last
        # The quote must belong to the last confirmed bar or the following
        # unfinished period. Never jump over missing history before the quote.
        left, right = period(observed, signal.timeframe, signal.calendar)
        if left >= last and right <= at:
            check["missing_period"] = [last, period(last, signal.timeframe, signal.calendar)[1]]
            fail("ANALYSIS_INPUT_PENDING", "等待最新收盘 K 线确认")
        if observed < bars[-1]["start"] or left > last:
            fail("ANALYSIS_INPUT_PENDING", "报价与最后确认柱不连续")
        verify_history(db, signal, bars, last, check)
        until = period(opening, signal.timeframe, signal.calendar)[0]
        if until > last:
            gap = [last, until]
    check["snapshot_simulation"] = True
    if opening > at:
        check["simulated_open"] = opening
    return gap


def stable(db, acct, row, data, cutoff):
    from sqlalchemy import select

    from ..trading import models as m

    facts = data["current"]["facts"]
    captured = acct.snapshot.get("captured_at")
    if not captured or not cutoff <= captured <= data["at"]:
        return False
    for table, key in [
        (m.Command, "updated_at"),
        (m.Assignment, "started_at"),
        (m.Assignment, "ended_at"),
    ]:
        for item in facts[table.__tablename__]:
            if key != "ended_at" and not item.get(key):
                return False
            if (item.get(key) or 0) > cutoff:
                return False
    if any(
        (item["facts"].get("changed_at") or 0) > cutoff
        for item in facts[m.PlanControl.__tablename__]
    ):
        return False
    commands = select(m.Command.id).where(m.Command.plan_id == row.id)
    return (
        db.scalar(
            select(m.Event.id)
            .where(
                m.Event.account_id == acct.id,
                m.Event.kind.not_in(
                    ("workflow_recovered", "workflow_issue")
                    if data.get("check", {}).get("snapshot_simulation")
                    else ("workflow_recovered",)
                ),
                (m.Event.plan_id == row.id) | m.Event.command_id.in_(commands),
                (m.Event.observed_at > cutoff) | (m.Event.occurred_at > cutoff),
            )
            .limit(1)
        )
        is None
    )
