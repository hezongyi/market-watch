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


def trend_price(bars, points):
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
    return line_value(line, len(bars) - 1)


def scheduled_bars(db, source, start, end):
    from ..calendar_profile import closures_from
    from ..composite_series import period
    from ..domain import calendar_from, scheduled_open
    from ..storage import HistoryVersion, MarketDataset, RealtimeMapping, instant

    revision = db.get(CompositeRevision, source.revision_id)
    history = db.get(HistoryVersion, revision.history_version_id)
    mapping = db.get(RealtimeMapping, revision.mapping_id)
    target = db.get(MarketDataset, mapping.target_dataset_id)
    profile = db.get(Instrument, target.instrument_id).calendar_profile
    historic = history.manifest.get("calendar_profile", {})
    calendars = [(calendar_from(source.calendar, p, explicit=True), closures_from(p)) for p in (historic, profile)]
    cursor = period(start, source.timeframe, source.calendar)[0]
    while cursor < end:
        left, right = period(cursor, source.timeframe, source.calendar)
        if right > end:
            break
        for minute in range(left, right, 60_000):
            calendar, closures = calendars[int(minute >= revision.seam)]
            if scheduled_open(instant(minute), calendar, closures=closures):
                yield left, right
                break
        cursor = right


def latest_complete_bar(db, source, bars, at):
    from ..composite_series import period

    bar = bars[-1] if bars else {}
    current = period(at, source.timeframe, source.calendar)[0]
    if (not bar.get("complete") or not bar.get("source_confirmed")
            or bar.get("session_conflict") or any(scheduled_bars(db, source, bar["end"], current))):
        fail("ANALYSIS_INPUT_PENDING", "等待最新收盘 K 线确认")
    return bar


def net_profit(acct, orders, at):
    snapshot = acct.snapshot
    fields = {"profit", "commission", "swap"}
    if (not snapshot.get("complete") or not snapshot.get("broker_online")
            or not 0 <= at - snapshot.get("captured_at", 0) <= FRESH_MS or not orders
            or any(o["status"] != "position" or not fields <= o.keys() for o in orders)):
        fail("ANALYSIS_INPUT_PENDING", "等待完整的券商持仓和费用快照")
    return sum((Decimal(o[key]) for o in orders for key in fields), Decimal(0))


def evaluate(db, acct, step, anchor, at, *, orders=(), since=None):
    condition, trigger = step.condition, step.condition.managed_exit
    kind = condition.kind
    evidence = {"source": "managed_exit_v1", "kind": kind}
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
        return {**evidence, "net_profit": str(value), "threshold": condition.threshold,
                "currency": acct.identity["currency"], "observed_at": acct.snapshot["captured_at"],
                "execution_deadline": at + trigger.window_minutes * 60_000}
    if kind == "at_time":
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
            if trigger.below_r is not None:
                side = Decimal(1 if anchor["order_type"] == "buy" else -1)
                entry = Decimal(anchor["open_price"])
                stop = anchor.get("risk_sl", anchor["sl"])
                risk = side * (entry - Decimal(stop)) if stop else Decimal(0)
                if risk <= 0:
                    fail("ORIGINAL_R_UNKNOWN", "无法确定初始风险距离")
                value = side * (Decimal(str(bar["close"])) - entry) / risk
                evidence["observed_r"] = str(value)
                if value >= Decimal(trigger.below_r):
                    return {**evidence, "observed_at": bar["end"], "consume": "TIME_R_NOT_MET"}
        else:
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
    deadline = observed_at + trigger.window_minutes * 60_000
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
                       deadline=min(spec.expires_at, evidence["execution_deadline"]), evidence=evidence)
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
