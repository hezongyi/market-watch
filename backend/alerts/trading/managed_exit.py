"""Approved close predicates and their evidence, independent of execution quotes."""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import CompositePreparation, CompositeRevision, Instrument, MarketComposite
from .domain import FRESH_MS, fail
from .market_basis import level_quote

LEVELS = {"at_or_above", "at_or_below"}


def supported(step):
    return (step.condition.kind in LEVELS or bool(step.condition.managed_exit)
            or (step.condition.kind == "immediate" and step.intent.action == "modify"
                and step.intent.tp is not None))


def candles(db, source, symbol, at, count, *, before=None):
    from ..composite_chart import chart_page
    from ..live_window import lower_bound

    revision = db.get(CompositeRevision, source.revision_id)
    composite = db.get(MarketComposite, source.composite_id)
    instrument = db.get(Instrument, composite.instrument_id) if composite else None
    if (not revision or not instrument or revision.composite_id != source.composite_id
            or revision.rules["aggregation_calendar"] != source.calendar
            or instrument.symbol.replace("_", "").replace("/", "") != symbol):
        fail("SOURCE_BINDING_CHANGED", "已批准行情、品种或日界线无法核对")
    if db.info.get("simulation_feed") is not None and db.get_bind().dialect.name == "sqlite":
        bars = db.info["simulation_feed"].closed(symbol, source.timeframe, at)
        return [bar for bar in bars if before is None or bar["start"] < before][-count:]
    if not db.get(CompositePreparation, revision.id):
        fail("ANALYSIS_INPUT_PENDING", "等待确认行情准备完成")
    try:
        page = chart_page(db, composite.id, source.timeframe, before=before, count=count, revision_id=revision.id,
                          now=at, retained=revision.seam < lower_bound(at))
    except ValueError as error:
        fail("ANALYSIS_INPUT_PENDING", str(error))
    return [bar for bar in page["bars"] if bar["end"] <= at]


def candles_covering(db, source, symbol, at, start):
    """Read the latest confirmed bars back through a trend line's oldest anchor."""
    bars = candles(db, source, symbol, at, 512)
    while bars and bars[0]["start"] > start:
        previous = candles(db, source, symbol, at, 2000, before=bars[0]["start"])
        if not previous or previous[-1]["start"] >= bars[0]["start"]:
            break
        bars = previous + bars
    return bars


def trend_price(bars, points, *, project_next=False):
    from ..chart_alert_domain import Line, LinePoint, line_value

    starts = {bar["start"]: i for i, bar in enumerate(bars)}
    anchors = []
    for point in points:
        index = starts.get(point.start)
        if index is None or bars[index].get("source_confirmed") is not True:
            fail("DRAWING_BINDING_CHANGED", "画线锚点必须对应已确认 K 线")
        price = Decimal(point.price)
        if point.field != "price" and price != Decimal(str(bars[index][point.field])):
            fail("DRAWING_BINDING_CHANGED", "画线锚点价格与确认行情不一致")
        anchors.append(LinePoint(time=point.start, index=index, price=price))
    if any(bar.get("source_confirmed") is not True for bar in bars[anchors[0].index:]):
        fail("ANALYSIS_INPUT_PENDING", "等待画线跨度内行情确认")
    line = Line(kind="trend_line", points=anchors, extend_right=True)
    return line_value(line, len(bars) if project_next else len(bars) - 1)


def check_trend_grid(points, tick):
    if (tick <= 0 or len(points) != 2 or points[0].start >= points[1].start
            or any(Decimal(p.price) <= 0 or Decimal(p.price) % tick for p in points)):
        fail("DRAWING_BINDING_CHANGED", "请按合约最小变动价位选择两个先后有序的锚点")


def confirmed_observation(bar, at):
    if (bar.get("source_confirmed") is not True or bar.get("session_conflict")
            or bar.get("time_closed") is False or not bar["start"] < bar["end"] <= at):
        return False
    return bar.get("complete") is True or (
        bar.get("complete") is False and bar.get("time_closed") is True
        and bar["end"] - bar["start"] > 60_000 and (bar.get("observed_minutes") or 0) > 0
    )


def review_reference(db, source, bars, offset, at):
    """Use real closed observations for the draft, retaining the latest-period check."""
    window = bars[-offset-1:]
    if len(window) != offset+1 or any(not confirmed_observation(b, at) for b in window):
        fail("ANALYSIS_INPUT_PENDING", f"{source.timeframe} 参考柱尚未确认或存在行情冲突")
    if any(a["end"] > b["start"] for a, b in zip(window, window[1:])):
        fail("ANALYSIS_INPUT_PENDING", "参考柱时间重叠，请刷新行情")
    check_latest_period(db, source, window[-1], at)
    return window[0], window[-1]


def historical_break(left, right):
    """NY17 FX only. Count absent weekday time without assuming a holiday."""
    from ..domain import NY
    from ..storage import instant

    if right - left > 74 * 3600000:
        fail("ANALYSIS_INPUT_PENDING", "趋势线区间缺少交易柱")
    def trading_hour(t):
        local = instant(t).astimezone(NY)
        return (local.weekday() * 24 + local.hour + 7) % 168 < 120

    return sum(trading_hour(t) for t in range(left, right, 3600000))


def trend_window(db, source, bars, points, at, *, drawing=False, history_gaps=None):
    """Count actual confirmed bars. Only consult the calendar for holes."""
    rows = [b for b in bars if b["start"] >= points[0].start]
    if len(rows)<2 or rows[0]["start"]!=points[0].start:
        fail("DRAWING_BINDING_CHANGED", "趋势线起点已不在确认行情中")
    if (any(not confirmed_observation(b, at) for b in rows)
            or any(a["end"] > b["start"] for a,b in zip(rows,rows[1:]))):
        fail("ANALYSIS_INPUT_PENDING", "趋势线区间有冲突或未确认的交易柱")
    # Drawing projects over observed bars. Review still checks missing scheduled periods.
    if not drawing:
        # Only the isolated minute teaching model may project over observed bars.
        estimated = (db is not None and getattr(db.info.get("simulation_feed"), "allow_gaps", False)
                     and db.get_bind().dialect.name == "sqlite")
        for a, b in zip(rows, rows[1:]):
            if estimated or a["end"] >= b["start"]:
                continue
            left, right = a["end"], b["start"]
            if not next(scheduled_bars(db, source, left, right), None):
                continue
            if history_gaps is not None:
                hours = historical_break(left, right)
                if not hours:
                    continue
                # A historical interruption is not proof of closure. Require two
                # observed bars after it and bind the exact interval at approval.
                if right < rows[-1]["start"] and hours <= 24 and len(history_gaps) < 8:
                    history_gaps.append([left, right])
                    continue
            fail("ANALYSIS_INPUT_PENDING", "趋势线区间缺少交易柱")
        check_latest_period(db, source, rows[-1], at)
    value = trend_price(rows, points)
    if value is None or value <= 0:
        fail("DRAWING_BINDING_CHANGED", "最新收盘线值须大于零")
    return rows, value


def verify_plan_trends(db, acct, spec, at):
    """Recheck draft anchors at review and again at approval against current data."""
    from .order_target import contract

    cache = set()
    for step in spec.steps:
        signal = step.condition.signal
        guard = step.condition.managed_exit
        if signal and signal.points and not signal.quality:
            source, points = signal, signal.points
        elif guard and guard.points:
            source, points = guard.candle, guard.points
        else:
            # Grants with a quality policy use entry_quality.review instead.
            continue
        tick = Decimal(contract(acct, step.intent)["tick_size"])
        key = (step.module, source.composite_id, source.revision_id, source.calendar, source.timeframe,
               step.intent.symbol, tick, tuple((p.start, p.field, p.price) for p in points))
        if key not in cache:
            check_trend_grid(points, tick)
            bars = candles_covering(db, source, step.intent.symbol, at, points[0].start)
            # Entry projects over observed trading bars, just like its editor.
            entry = bool(signal and signal.points and step.module == "entry")
            rows, _ = trend_window(db, source, bars, points, at, drawing=entry)
            if entry:
                check_latest_period(db, source, rows[-1], at)
            cache.add(key)


def preview_trend(db, acct, q, at):
    """Read-only validation for the four editors. No order, draft or subscription."""
    from .market_basis import sources

    rule = next((r for r in acct.snapshot.get("instruments", []) if r["symbol"] == q.symbol), None)
    if not rule or Decimal(rule["tick_size"]) != Decimal(q.tick):
        fail("INSTRUMENT_CHANGED","合约精度已变化，请重新核对")
    if q.module != "entry" and q.timeframe not in ("H4","D1"):
        fail("UNSUPPORTED_RULE","此规则只支持 H4 和 D1")
    if q.timeframe == "M1" and acct.identity.get("environment") != "demo":
        fail("DEMO_POLICY","M1 仅支持模拟账户")
    check_trend_grid(q.points, Decimal(q.tick))
    source = sources(db,acct,{q.symbol}).get(q.symbol)
    if (not source or q.composite_id.startswith("mt4-btc:") or
            any(source[k] != getattr(q,k) for k in ("composite_id","revision_id","calendar"))):
        fail("SOURCE_BINDING_CHANGED","行情来源或修订已变化，请重新核对")
    bars = candles_covering(db,q,q.symbol,at,q.points[0].start)
    rows, value = trend_window(db,q,bars,q.points,at,drawing=True)
    if len(rows) != q.count or rows[-1]["start"] != q.latest:
        fail("DRAWING_BINDING_CHANGED","已确认柱已变化，请刷新后重新核对")
    by_time = {b["start"]: b for b in rows}
    for p, prices in zip(q.points, q.ohlc, strict=True):
        if any(Decimal(str(by_time[p.start][k])) != Decimal(v)
               for k,v in zip(("open","high","low","close"),prices,strict=True)):
            fail("DRAWING_BINDING_CHANGED","锚点行情已修订，请重新选择")
    return dict(value=format(value,"f"),latest=q.latest,count=q.count,revision_id=q.revision_id,timeframe=q.timeframe)


def bound_calendar(db, source):
    from ..calendar_profile import closures_from
    from ..domain import calendar_from, scheduled_open
    from ..storage import HistoryVersion, MarketDataset, RealtimeMapping, instant

    revision = db.get(CompositeRevision, source.revision_id)
    if not revision:
        fail("SOURCE_BINDING_CHANGED", "已批准行情版本不可用")
    history = db.get(HistoryVersion, revision.history_version_id)
    mapping = db.get(RealtimeMapping, revision.mapping_id)
    target = db.get(MarketDataset, mapping.target_dataset_id) if mapping else None
    if not history or not target:
        fail("SOURCE_BINDING_CHANGED", "已批准行情日历不可用")
    profile = db.get(Instrument, target.instrument_id).calendar_profile
    historic = history.manifest.get("calendar_profile", {})
    calendars = [(calendar_from(source.calendar, p, explicit=True), closures_from(p)) for p in (historic, profile)]
    def is_open(minute):
        calendar, closures = calendars[int(minute >= revision.seam)]
        return scheduled_open(instant(minute), calendar, closures=closures)

    return is_open


def scheduled_bars(db, source, start, end):
    from ..composite_series import period

    is_open = bound_calendar(db, source)
    cursor = period(start, source.timeframe, source.calendar)[0]
    while cursor < end:
        left, right = period(cursor, source.timeframe, source.calendar)
        if right > end:
            break
        for minute in range(left, right, 60_000):
            if is_open(minute):
                yield left, right
                break
        cursor = right


def check_latest_period(db, source, bar, at):
    from ..composite_series import period

    current = period(at, source.timeframe, source.calendar)[0]
    if any(scheduled_bars(db, source, bar["end"], current)):
        fail("ANALYSIS_INPUT_PENDING", "等待最新收盘 K 线确认")


def latest_complete_bar(db, source, bars, at):
    bar = bars[-1] if bars else {}
    if not bar.get("complete") or not bar.get("source_confirmed") or bar.get("session_conflict"):
        fail("ANALYSIS_INPUT_PENDING", "等待最新收盘 K 线确认")
    check_latest_period(db, source, bar, at)
    return bar


def bind_offsets(db, acct, body, prior, at):
    """Freeze ATR14 and tick-aligned levels in the version that the user reviews."""
    from .entry_signal import threshold
    from .inputs import candle_capture_bar
    from .order_target import contract
    from .schemas import OffsetSource, Step

    approved = {s["id"]:s for s in prior.get("steps", [])}
    for data in body["steps"]:
        if not data.get("exit_offset"):
            continue
        step = Step.model_validate(data)
        offset = step.exit_offset
        old = approved.get(step.id, {})
        if (offset.reference and old.get("exit_offset") == data["exit_offset"]
                and old.get("condition") == data["condition"] and old["intent"]["symbol"] == step.intent.symbol
                and old["intent"]["rule_version"] == step.intent.rule_version):
            continue
        condition = step.condition
        source = condition.market or condition.managed_exit.candle
        symbol = step.intent.symbol
        binding = OffsetSource(**source.model_dump(exclude={"timeframe"}), timeframe=offset.timeframe)
        if binding.composite_id.startswith("mt4-btc:"):
            from . import btc_feed
            from .candle_capture import capture_period
            end = capture_period(at, binding.timeframe, binding.calendar)[0]
            bar = btc_feed.bars(db, binding, end)[-1]
        else:
            bar = latest_complete_bar(db, binding, candles(db, binding, symbol, at, 2), at)
        sample = candle_capture_bar(db, binding, bar["start"], at=at)
        data["exit_offset"]["reference"] = dict(start=bar["start"], atr=str(sample["atr"]),
                                                history_revision=str(sample["history_revision"]))
        direction = "above" if condition.kind.endswith("above") else "below"
        data["condition"]["threshold"] = threshold(offset.base, direction, contract(acct, step.intent),
                                                    atr=sample["atr"], multiplier=offset.multiplier)


def net_profit(acct, orders, at):
    snapshot = acct.snapshot
    fields = {"profit", "commission", "swap"}
    if (not snapshot.get("complete") or not snapshot.get("broker_online")
            or not 0 <= at - snapshot.get("captured_at", 0) <= FRESH_MS or not orders
            or any(o["status"] != "position" or not fields <= o.keys() for o in orders)):
        fail("ANALYSIS_INPUT_PENDING", "等待完整的券商持仓和费用快照")
    return sum((Decimal(o[key]) for o in orders for key in fields), Decimal(0))


def original_r(anchor):
    entry = Decimal(anchor["open_price"])
    stop = anchor.get("risk_sl", anchor.get("sl"))
    side = 1 if anchor["order_type"] == "buy" else -1
    risk = side * (entry - Decimal(stop)) if stop else Decimal(0)
    if anchor.get("risk_basis")=="unknown" or risk <= 0:
        fail("ORIGINAL_R_UNKNOWN", "无法确定初始风险距离")
    return side, entry, risk


def drawdown(db, plan, step, anchor, quote):
    """Track favorable distance in price units so 1/3 R cannot round across a trigger."""
    from . import models as m
    from .portions import remember

    side, entry, risk = original_r(anchor)
    field = "bid" if side == 1 else "ask"
    if not quote.get(field):
        fail("QUOTE_STALE", "等待获批报价侧")
    stamp = quote["observed_at"]
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
    state = row.evidence.get("drawdown", {}) if row else {}
    if stamp <= state.get("observed_at", 0):
        return None
    current = side * (Decimal(quote[field]) - entry)
    updated = dict(observed_at=stamp, current_r=str(current / risk))
    if "peak" not in state and current < Decimal(step.condition.threshold) * risk:
        remember(db, plan, step, drawdown=updated)
        return None
    peak = max(Decimal(state["peak"]), current) if "peak" in state else current
    limit = peak - Decimal(step.condition.managed_exit.drawdown_r) * risk
    updated.update(activated_at=state.get("activated_at", stamp), peak=str(peak),
                   peak_r=str(peak / risk), exit_r=str(limit / risk))
    remember(db, plan, step, drawdown=updated)
    if current <= limit:
        return dict(source="drawdown_r", price=quote[field], quote_side=field,
                    revision_id=step.condition.market.revision_id, **updated)


def closed_signal(db, plan, step, since, at, last):
    """Replay confirmed closes oldest first, stopping at the first gap or qualifying close."""
    from .portions import remember

    condition = step.condition
    trigger = condition.managed_exit
    source = trigger.candle
    cursor = max(since, last)
    expected = [(start,end) for start,end in scheduled_bars(db, source, cursor, at) if end > cursor]
    if not expected:
        return None
    first = min(trigger.points[0].start, expected[0][0]) if trigger.points else expected[0][0]
    bars = candles_covering(db, source, step.intent.symbol, at, first)
    lookup = {(bar["start"],bar["end"]):i for i,bar in enumerate(bars)}
    for slot in expected:
        index = lookup.get(slot)
        if index is None:
            fail("ANALYSIS_INPUT_PENDING", "等待补齐确认柱")
        bar = bars[index]
        if not bar.get("complete") or not bar.get("source_confirmed") or bar.get("session_conflict"):
            fail("ANALYSIS_INPUT_PENDING", "等待收盘行情确认")
        if trigger.points:
            line = bars[:index+1]
            if trigger.points[-1].start > bar["start"]:
                continue
            if any(key not in lookup for key in scheduled_bars(db, source, first, bar["end"])):
                fail("ANALYSIS_INPUT_PENDING", "等待补齐趋势线跨度内的确认柱")
            level = trend_price(line, trigger.points)
        else:
            level = Decimal(condition.threshold)
        value = Decimal(str(bar["close"]))
        if {"close_above":value >= level, "close_below":value <= level,
                "line_above":value > level, "line_below":value < level}[condition.kind]:
            return dict(source="managed_exit_v1", kind=condition.kind, threshold=str(level), price=str(value),
                        observed_at=bar["end"], bar_start=bar["start"], bar_end=bar["end"], **source.model_dump())
    remember(db, plan, step, checked_close=expected[-1][1], waiting_reason=None)
    return None


def evaluate(db, acct, step, anchor, at, *, orders=(), since=None):
    condition, trigger = step.condition, step.condition.managed_exit
    kind = condition.kind
    evidence = {"source": "managed_exit_v1", "kind": kind}
    if kind == "drawdown_r":
        original_r(anchor)
        return None  # Review validates the reference without advancing the peak.
    if kind == "boundary_v1":
        from .boundaries import require
        require(db, acct, step)
        return None  # Preview cannot consume or arm an approved crossing.
    if kind == "net_profit":
        if not orders:
            return None
        value = net_profit(acct, orders, at)
        if value < Decimal(condition.threshold):
            return None
        snapshot_time = acct.snapshot["captured_at"]
        return {**evidence, "net_profit": str(value), "threshold": condition.threshold,
                "currency": acct.identity["currency"], "observed_at": acct.snapshot["captured_at"],
                "execution_deadline": (snapshot_time + step.exit_window_seconds * 1000
                                       if step.exit_window_seconds else at + trigger.window_minutes * 60_000)}
    if kind == "at_time":
        if step.exit_window_seconds and since is None and at >= trigger.execute_at:
            fail("EXIT_WINDOW_MISSED", "请设置未来的平仓时刻")
        if at < trigger.execute_at:
            return None
        observed_at = trigger.execute_at
    else:
        count = 512 if trigger.after_bars else 3
        bars = candles(db, trigger.candle, step.intent.symbol, at, count)
        if trigger.points:
            bars = candles_covering(db, trigger.candle, step.intent.symbol, at,
                                    min(point.start for point in trigger.points))
        if not bars:
            fail("ANALYSIS_INPUT_PENDING", "等待已收盘行情")
        if trigger.after_bars:
            if trigger.below_r is not None:
                original_r(anchor)
            from .archive import stamp
            from .monthly import instant, zone

            filled = anchor.get("filled_at_utc") or instant(stamp(anchor.get("open_time") or anchor.get("broker_time")), zone(acct))
            if filled is None or filled > at:
                fail("FILL_TIME_UNKNOWN", "须核实券商成交时区与时间")
            if bars[0]["start"] > filled:
                fail("ANALYSIS_INPUT_PENDING", "成交至今的确认 K 线覆盖不足")
            from itertools import islice

            expected = list(islice(scheduled_bars(db, trigger.candle, filled, at), trigger.after_bars))
            if len(expected) < trigger.after_bars:
                return None
            lookup = {(bar["start"],bar["end"]):bar for bar in bars}
            selected = [lookup.get(slot) for slot in expected]
            if any(not bar or bar.get("source_confirmed") is not True or not bar.get("complete")
                   or bar.get("session_conflict") for bar in selected):
                fail("ANALYSIS_INPUT_PENDING", "等待成交后计数所需的完整 K 线")
            bar = selected[-1]
            if step.exit_window_seconds and (since is None or bar["end"] <= since):
                fail("EXIT_WINDOW_MISSED", "目标收盘已过，请重新选择未来时点")
            if trigger.below_r is not None:
                side, entry, risk = original_r(anchor)
                value = side * (Decimal(str(bar["close"])) - entry) / risk
                evidence["observed_r"] = str(value)
                if value >= Decimal(trigger.below_r):
                    return {**evidence, "observed_at": bar["end"], "consume": "TIME_R_NOT_MET"}
        else:
            if step.exit_window_seconds and since is None:
                return None  # A pre-approval close cannot arm a new rule.
            bar = latest_complete_bar(db, trigger.candle, bars, at)
            value = Decimal(str(bar["close"]))
            if trigger.points:
                level = trend_price(bars, trigger.points)
                start = trigger.points[0].start
                actual = {(b["start"], b["end"]) for b in bars if b["start"] >= start
                          and b.get("complete") and not b.get("session_conflict")}
                if any(slot not in actual for slot in scheduled_bars(db, trigger.candle, start, bar["end"])):
                    fail("ANALYSIS_INPUT_PENDING", "画线跨度内存在缺失或未确认 K 线")
            else:
                level = Decimal(condition.threshold)
            hit = {"close_above": value >= level, "close_below": value <= level,
                   "line_above": value > level, "line_below": value < level}[kind]
            if not hit:
                return None
            evidence.update(threshold=str(level), price=str(value))
        observed_at = bar["end"]
        evidence.update(bar_start=bar["start"], bar_end=observed_at, close=str(bar["close"]),
                        **trigger.candle.model_dump())
    deadline = observed_at + (step.exit_window_seconds or trigger.window_minutes * 60) * 1000
    if at >= deadline:
        if (since is not None and observed_at >= since) or kind in {"at_time", "after_bars"}:
            fail("EXIT_WINDOW_MISSED", "触发已超过批准的执行窗口")
        return None
    return {**evidence, "observed_at": observed_at, "execution_deadline": deadline}


def check_existing_tp(step, order, *, clear_predecessor=False):
    """Review a broker-held exit at the same level before starting OMS management."""
    tp = Decimal(order.get("tp", "0"))
    if (tp > 0 and step.condition.source == "mt4_exit_v1"
            and tp == Decimal(step.condition.threshold) and not (step.retain_broker_tp or clear_predecessor)):
        fail("BROKER_TP_CONFLICT", "同价位已有券商止盈，请先核实清除或明确保留")


def remember_trail(db, plan, step, evidence):
    from . import models as m

    key = (plan.id, plan.approved_version, step.id)
    row = db.get(m.ConditionState, key)
    if not row:
        row = m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id, evidence={})
        db.add(row)
    row.evidence = {**row.evidence, "trail": evidence}
    db.flush()


def trail_candidate(db, acct, plan, step, at):
    from . import models as m
    from .domain import digest
    from .handoff import verified_order
    from .order_target import contract
    from .position_watch import level_observation
    from .schemas import Condition
    from .service import event

    alias = step.intent.position_step
    bound = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
    if not bound or not bound.evidence.get("position_id"):
        return None
    pos = db.get(m.Position, bound.evidence["position_id"])
    order = verified_order(db, acct, pos)
    quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE", "等待新鲜券商报价")
    identity = digest([step.rule_id, pos.id])
    if step.condition.kind == "boundary_v1":
        from .boundaries import tighten
        return tighten(db, acct, plan, step, pos, order, contract(acct, step.intent), identity, at)
    if step.condition.kind == "protection_v1":
        from .protection import candidate
        return candidate(db, acct, plan, step, pos, order, contract(acct, step.intent), identity, at)
    arm_key = "trail-armed:" + identity
    armed = db.scalar(select(m.Event).where(m.Event.account_id == acct.id, m.Event.source_key == arm_key))
    if not armed:
        r = Condition(kind="at_or_above", source="mt4_r_v1", threshold=step.condition.threshold)
        hit = level_observation(pos.anchor, level_quote(db, acct, step, quote, at), r)
        if not hit:
            return None
        event(db, acct, "trail_armed", {"step_id": step.id, **hit}, key=arm_key, plan_id=plan.id)
        remember_trail(db, plan, step, {"state": "armed", **hit})
        return None
    trigger = step.condition.managed_exit
    bars = candles(db, trigger.candle, step.intent.symbol, at, 2)
    bar = latest_complete_bar(db, trigger.candle, bars, at)
    deadline = bar["end"] + trigger.window_minutes * 60_000
    if bar["end"] <= armed.payload["observed_at"] or at >= deadline:
        return None
    occurrence = digest([identity, trigger.candle.revision_id, bar["start"]])
    key = "trail:" + occurrence
    if db.scalar(select(m.Event.id).where(m.Event.account_id == acct.id, m.Event.source_key == key)):
        return None
    buy = order["order_type"] == "buy"
    tick = Decimal(contract(acct, step.intent)["tick_size"])
    level = Decimal(str(bar["low" if buy else "high"]))
    stop = (level / tick).to_integral_value(rounding=ROUND_FLOOR if buy else ROUND_CEILING) * tick
    current = Decimal(order["sl"])
    evidence = {"parent_step": step.id, "observed_at": bar["end"], "bar_start": bar["start"],
                "bar_end": bar["end"], "stop": format(stop, "f"), "previous_sl": order["sl"], "tp": order["tp"],
                "execution_deadline": deadline, "occurrence": occurrence, "position_id": pos.id,
                **trigger.candle.model_dump()}
    if stop <= 0 or current <= 0 or (stop <= current if buy else stop >= current):
        event(db, acct, "trail_preserved", evidence, key=key, plan_id=plan.id)
        remember_trail(db, plan, step, {**evidence, "state": "preserved"})
        return None
    return evidence


def submit_trail(db, acct, plan, spec, step, evidence, at):
    from .commands import register
    from .management import resolve_position
    from .service import event

    occurrence = evidence["occurrence"]
    key = "trail:" + occurrence
    intent = step.intent.model_copy(update={"sl": evidence["stop"], "sl_policy": "fixed_v1"})
    try:
        cmd = register(db, acct, plan, spec, step.model_copy(update={"intent": intent, "rule_id": occurrence[:36]}),
                       resolve_position(db, acct, plan.id, plan.approved_version, intent), at=at,
                       request_id=key, command_step="trail_" + occurrence[:32], intent_hash=occurrence,
                       deadline=spec.bounded(evidence["execution_deadline"]), evidence=evidence,
                       wait_before_send=bool(evidence.get("once_at")))
    except CapabilityError as error:
        if error.code not in {"PROTECTION_DISTANCE", "ALREADY_PROTECTED"}:
            raise
        if step.condition.kind in {"protection_v1","boundary_v1"} and error.code == "PROTECTION_DISTANCE":
            remember_trail(db, plan, step, {**evidence, "state": "waiting", "reason": error.code})
            return None
        event(db, acct, "trail_preserved", {**evidence, "reason": error.code}, key=key, plan_id=plan.id)
        remember_trail(db, plan, step, {**evidence, "state": "preserved", "reason": error.code})
        return None
    event(db, acct, "trail_triggered", evidence, key=key, plan_id=plan.id, command_id=cmd.id)
    remember_trail(db, plan, step, {**evidence, "state": "submitted", "command_id": cmd.id})
    return cmd
