"""Pure decisions shared by review, replay and the supervised entry worker."""

from decimal import ROUND_FLOOR, Decimal

from .domain import fail
from .order_target import price


def threshold(base, direction, rule, *, atr=None, multiplier=None):
    value = Decimal(base)
    if multiplier is None:
        if value % Decimal(rule["tick_size"]):
            fail("PRICE_STEP", "目标价不符合合约精度")
    else:
        if atr is None or Decimal(atr) <= 0 or Decimal(multiplier) <= 0:
            fail("ANALYSIS_INPUT_PENDING", "等待已确认的 ATR")
        offset = Decimal(atr) * Decimal(multiplier)
        value += offset if direction == "above" else -offset
    result = price(value, rule, up=direction == "above")
    if Decimal(result) <= 0:
        fail("PRICE_STEP", "偏移后的价格必须大于零")
    return result


def capture_levels(bar, atr, side, rule, *, offset=None, offset_atr=None, estimate_at=None):
    from .managed_exit import confirmed_observation

    observed = estimate_at is not None and confirmed_observation(bar, estimate_at)
    if (bar.get("source_confirmed") is not True or not (observed or bar.get("complete"))
            or bar.get("session_conflict") or Decimal(str(bar["low"])) > Decimal(str(bar["high"]))):
        fail("ANALYSIS_INPUT_PENDING", "等待参考柱确认")
    high = threshold(str(bar["high"]), "above", rule, atr=atr, multiplier="0.3")
    low = threshold(str(bar["low"]), "below", rule, atr=atr, multiplier="0.3")
    entry, stop = (high, low) if side == "buy" else (low, high)
    # Keep the legacy protective stop independent from the entry distance.
    if offset is not None:
        buy = side == "buy"
        entry = threshold(str(bar["high" if buy else "low"]), "above" if buy else "below", rule,
                          atr=offset_atr if offset.period != 14 else atr, multiplier=offset.multiplier)
    return {"entry": entry, "initial_sl": stop}


def confirmed(close, level, direction, *, previous=None, prior_level=None):
    sign = 1 if direction == "above" else -1
    if sign * (Decimal(str(close)) - Decimal(level)) <= 0:
        return False
    if previous is None and prior_level is None:
        return True
    if previous is None or prior_level is None:
        fail("ANALYSIS_INPUT_PENDING", "等待穿越前值")
    return sign * (Decimal(str(previous)) - Decimal(prior_level)) <= 0


def freeze(close_bar, level, direction, atr, *, started, cutoff, window_ms, trend=False, **cross):
    from .managed_exit import confirmed_observation

    end = close_bar["end"]
    if not started < end < cutoff:
        return None
    usable = confirmed_observation(close_bar, end) if trend else close_bar.get("complete")
    if (not usable or close_bar.get("source_confirmed") is not True
            or close_bar.get("session_conflict") or Decimal(atr) <= 0):
        fail("ANALYSIS_INPUT_PENDING", "等待信号柱和 ATR 确认")
    if not confirmed(close_bar["close"], level, direction, **cross):
        return None
    return {"threshold": str(level), "close": str(close_bar["close"]), "atr14": str(atr),
            "start": close_bar["start"], "observed_at": end, "direction": direction,
            "execution_deadline": min(cutoff, end + window_ms)}


def market_terms(signal, quote, rule, intent, chase, at):
    """Constrain both edges of the broker's symmetric slippage allowance."""
    if not signal["observed_at"] <= at < signal["execution_deadline"]:
        fail("ENTRY_WINDOW_MISSED", "收盘信号已过期")
    reference = quote["ask" if intent.order_type.startswith("buy") else "bid"]
    distance = abs(Decimal(reference) - Decimal(signal["close"]))
    room = Decimal(chase) * Decimal(signal["atr14"]) - distance
    tick = Decimal(rule["tick_size"])
    ticks = (min(room, Decimal(intent.max_deviation)) / tick).to_integral_value(rounding=ROUND_FLOOR)
    if ticks < 1:
        fail("CHASE_LIMIT", "当前报价及允许偏离超出获批追入范围")
    return {"price": reference, "max_deviation": format(ticks * tick, "f")}


def periods(db, source, start, end):
    from .btc_feed import PREFIX
    from .candle_capture import capture_period
    from .managed_exit import scheduled_bars

    if not source.composite_id.startswith(PREFIX):
        yield from scheduled_bars(db, source, start, end)
        return
    while start < end:
        left, right = capture_period(start, source.timeframe, source.calendar)
        if right > end:
            break
        yield left, right
        start = right


def next_close(db, step, at, cutoff):
    source = step.condition.signal or step.condition.capture
    if not source or (step.condition.capture and source.trigger != "close") or (
            step.condition.signal and step.intent.order_type not in {"buy", "sell"}):
        return None
    next_bar = next(periods(db, source, at, max(at + 14 * 86400000, min(cutoff, at + 366 * 86400000))), None)
    if not next_bar or next_bar[1] >= cutoff:
        fail("NO_ENTRY_CLOSE", "有效期内没有可用收盘，请延长入场期限")
    return next_bar[1]


# Production admission is per verified combination. Demo acceptance is isolated.
def indicator_admission(db, acct, revision_id, symbol, timeframe, *, acceptance=False):
    from ..storage import Preference

    key = f"entry-indicator:sma20_v1:{acct.id}:{revision_id}:{symbol}:{timeframe}"
    row = db.get(Preference, key)
    if not row:
        return False
    if row.value.get("verified") and row.value.get("receipt") and row.value.get("replay"):
        return True
    from ..storage import now_ms
    return bool(acceptance and acct.identity["environment"] == "demo" and timeframe == "M1"
                and row.value.get("replay") and now_ms() < row.value.get("acceptance_until", 0))


def require_admission(db, acct, step):
    source = step.condition.signal
    if source and source.basis == "sma20_v1" and not indicator_admission(
            db, acct, source.revision_id, step.intent.symbol, source.timeframe, acceptance=True):
        fail("INDICATOR_UNVERIFIED", "该行情版本和周期尚未通过 SMA20 交易验收")


def indicators(db, acct, selected):
    from sqlalchemy import select

    from ..storage import Preference

    keys = {symbol: {frame: f"entry-indicator:sma20_v1:{acct.id}:{binding['revision_id']}:{symbol}:{frame}"
                     for frame in ["M1", "H1", "H4", "D1"]
                     if frame != "M1" or acct.identity["environment"] == "demo"}
            for symbol, binding in selected.items() if symbol != "BTCUSD"}
    if not keys:
        return {}
    rows = db.scalars(select(Preference).where(Preference.key.in_(
        [key for frames in keys.values() for key in frames.values()])))
    verified = {r.key for r in rows if r.value.get("verified") and r.value.get("receipt") and r.value.get("replay")}
    return {symbol: [frame for frame, key in frames.items() if key in verified] for symbol, frames in keys.items()}


def offset_preview(db, acct, q, at):
    from types import SimpleNamespace

    from .inputs import candle_capture_bar
    from .managed_exit import candles, latest_complete_bar
    from .market_basis import sources

    if q.symbol not in {i["symbol"] for i in acct.snapshot.get("instruments", [])}:
        fail("INSTRUMENT_CHANGED", "当前账户没有该合约")
    source = sources(db, acct, {q.symbol}).get(q.symbol)
    if not source or source["revision_id"] != q.revision_id or source["composite_id"].startswith("mt4-btc:"):
        fail("SOURCE_BINDING_CHANGED", "请重新核对自建行情")
    binding = SimpleNamespace(**{"mapping_id": None, "history_version_id": None,
                                 **source, "timeframe": q.timeframe})
    # A preview uses actual confirmed observations. Never change execution coverage.
    bars = candles(db, binding, q.symbol, at, 2)
    bar = bars[-1] if bars else {}
    if not (q.timeframe in {"H1", "H4", "D1"} and bar.get("time_closed") is True
            and bar.get("source_confirmed") is True and not bar.get("session_conflict")
            and bar.get("observed_minutes", 0) > 0 and bar["end"] <= at):
        bar = latest_complete_bar(db, binding, bars, at)
    ref = candle_capture_bar(db, binding, bar["start"], at=at, atr_period=q.period)
    return dict(period=q.period, atr=ref["atr"], end=bar["end"], revision_id=q.revision_id)


def offset_evidence(sample, period):
    from .domain import digest

    bar = sample["bar"]
    return dict(algorithm=sample["algorithm"], run_id=sample["run_id"],
                input_revision=sample.get("run_input_revision", sample["input_revision"]),
                end=bar["end"], period=period,
                candle_digest=digest([bar[k] for k in ("start", "end", "high", "low", "close")]))


def trend_threshold(db, source, bar, line, at):
    """The offset belongs to this close only. ATR14 for chase limits stays independent."""
    from .inputs import candle_capture_bar

    if not source.multiplier:
        return line
    sample = candle_capture_bar(db, source, bar["start"], at=at, atr_period=source.offset_atr_period or 14)
    if any(sample["bar"].get(k) != bar.get(k) for k in ("start", "end", "high", "low", "close")):
        fail("SOURCE_BINDING_CHANGED", "趋势线和 ATR 参考柱不一致")
    distance = Decimal(sample["atr"]) * Decimal(source.multiplier)
    value = line + distance if source.direction == "above" else line - distance
    if distance <= 0 or value <= 0:
        fail("PRICE_STEP", "请核对趋势线和 ATR 偏移")
    return value


def watch_history(db, acct, symbol, source):
    from .watch_policy import enabled

    feed = db.info.get("simulation_feed") if db is not None else None
    return (enabled(acct) and symbol in {"EURUSD", "USDCAD"}
            and source.calendar == "ny17" and source.timeframe in {"H1", "H4", "D1"}
            and not source.multiplier and not getattr(feed, "strict_practice", False))


def rolling_target(db, source, bars, at, rule, observed=False):
    """Project exactly one trading bar beyond the last confirmed observation."""
    from .managed_exit import trend_price, trend_window

    gaps = [] if observed else None
    rows, _ = trend_window(db, source, bars, source.points, at, history_gaps=gaps)
    level = trend_price(rows, source.points, project_next=True)
    if level is None or level <= 0:
        fail("DRAWING_BINDING_CHANGED", "当前趋势线投影须大于零")
    bar = rows[-1]
    require_close_tail(db, source, {"bar": bar})
    raw = trend_threshold(db, source, bar, level, at)
    target = price(raw, rule, up=source.direction == "above")
    if Decimal(target) <= 0:
        fail("PRICE_STEP", "挂单目标必须为正")
    return dict(price=target, line=format(level, "f"), offset=format(raw - level, "f"),
                reference_end=bar["end"], revision_id=source.revision_id,
                **({"history_gaps": gaps} if observed else {}))


def trend_cross(db, source, symbol, end, at, rule):
    from .managed_exit import candles_covering, trend_price, trend_window

    bars = candles_covering(db, source, symbol, end, source.points[0].start)
    rows, line = trend_window(db, source, bars, source.points, end, drawing=True)
    prior, current = rows[-2:]
    if current["end"] != end or prior["start"] < source.points[1].start:
        fail("ANALYSIS_INPUT_PENDING", "等待锚点之后的收盘柱")
    if prior["end"] < current["start"] and next(periods(db, source, prior["end"], current["start"]), None):
        fail("ANALYSIS_INPUT_PENDING", "相邻两根收盘柱之间缺少交易时段")
    baseline = trend_price(rows[:-1], source.points)

    def boundary(bar, value):
        raw = trend_threshold(db, source, bar, value, at)
        return Decimal(price(raw, rule, up=source.direction == "above"))

    return prior, current, boundary(prior, baseline), boundary(current, line)


def bind(db, acct, step, body, at, plan_id=None):
    from ..history_retention import lock_reference_values
    from ..mt4_continuation import sources
    from ..storage import CompositeRevision
    from . import btc_feed
    from .entry_quality import bind_policy, grant
    from .inputs import candle_capture_bar
    from .managed_exit import candles, latest_complete_bar
    from .order_target import contract
    from .service import capture_sources, check_terminal
    # Never trust a policy or evidence supplied by a mobile or MCP client.
    source = step.condition.signal.model_copy(update={"quality":None})
    symbol = step.intent.symbol
    require_admission(db, acct, step)
    if source.timeframe == "M1" and acct.identity["environment"] != "demo":
        fail("DEMO_POLICY", "M1 仅供模拟账户验收")
    btc = source.composite_id.startswith(btc_feed.PREFIX)
    selected = (btc_feed.source(db, acct) if btc and symbol == "BTCUSD" else
                sources(db, acct, ready=False).get(symbol) or capture_sources(db, {symbol}, calendars=("utc0", "ny17")).get(symbol))
    if not selected or any(selected[k] != getattr(source, k) for k in ("composite_id", "revision_id", "calendar")):
        fail("SOURCE_BINDING_CHANGED", "请选择当前账户唯一匹配的自建行情")
    if btc:
        history, mapping = source.revision_id, None
        lock_reference_values(db, {"history_version_id": history})
    else:
        revision = db.get(CompositeRevision, source.revision_id)
        check_terminal(db, acct, revision, symbol)
        history, mapping = revision.history_version_id, revision.mapping_id
        lock_reference_values(db, {"composite_revision_id": source.revision_id})
    if source.history_version_id not in (None, history) or source.mapping_id not in (None, mapping):
        fail("SOURCE_BINDING_CHANGED", "自建行情版本不匹配")
    source = source.model_copy(update={"history_version_id": history, "mapping_id": mapping})
    body["condition"]["signal"] = source.model_dump(exclude={"reference","quality"})
    if source.points:
        from .managed_exit import check_trend_grid
        check_trend_grid(source.points, Decimal(contract(acct,step.intent)["tick_size"]))
    policy = grant(db,acct,plan_id,step,at)
    if policy:
        level,stamp=bind_policy(db,source,symbol,at,policy,plan_id)
        body["condition"]["signal"]["quality"]=stamp
        if source.points:
            body["intent"]["price"]=price(level,contract(acct,step.intent),up=source.direction=="above")
        else:
            body["intent"]["price"]=threshold(source.base,source.direction,contract(acct,step.intent))
        return
    if source.points and not btc:
        from .managed_exit import candles_covering, check_latest_period, trend_window

        bars = candles_covering(db, source, symbol, at, source.points[0].start)
        if source.trend_pending_v1:
            body["intent"]["price"] = rolling_target(db, source, bars, at, contract(acct, step.intent), watch_history(db, acct, symbol, source))["price"]
            return
        rows, level = trend_window(db, source, bars, source.points, at, drawing=True)
        check_latest_period(db, source, rows[-1], at)
        level = trend_threshold(db, source, rows[-1], level, at)
        body["intent"]["price"] = price(level, contract(acct, step.intent), up=source.direction == "above")
        return
    if source.basis != "price":
        if btc:
            fail("SOURCE_BINDING_CHANGED", "该行情源暂不支持趋势线与指标")
        _, bar, _, level = curve(db, source, symbol, at)
        latest_complete_bar(db, source, [bar], at)
        body["intent"]["price"] = price(level, contract(acct, step.intent), up=source.direction == "above")
        return
    atr = None
    if source.multiplier:
        if btc:
            from .candle_capture import capture_period
            end = capture_period(at, source.timeframe, source.calendar)[0]
            bar = btc_feed.bars(db, source, end)[-1]
        elif source.timeframe in {"H1", "H4", "D1"}:
            from .managed_exit import review_reference
            bar, _ = review_reference(db, source, candles(db, source, symbol, at, 2), 0, at)
        else:
            bar = latest_complete_bar(db, source, candles(db, source, symbol, at, 2), at)
        reference = candle_capture_bar(db, source, bar["start"], at=at, atr_period=source.offset_atr_period or 14)
        atr = reference["atr"]
        frozen = {"start": bar["start"], "atr": str(atr), "history_revision": str(reference["history_revision"])}
        if not btc:
            frozen["evidence"] = offset_evidence(reference, source.offset_atr_period or 14)
        body["condition"]["signal"]["reference"] = frozen
    body["intent"]["price"] = threshold(source.base, source.direction, contract(acct, step.intent),
                                          atr=atr, multiplier=source.multiplier)


def require_close_tail(db, source, sample):
    """A sparse candle can be closed while its last tradable M1 is still in flight."""
    from ..composite_series import read_window
    from .managed_exit import scheduled_bars
    bar = sample["bar"]
    if bar.get("complete"):
        return
    minute = source.model_copy(update={"timeframe": "M1"})
    last = next(iter(reversed(list(scheduled_bars(db, minute, bar["start"], bar["end"])))), None)
    if not last:
        fail("ANALYSIS_INPUT_PENDING", "等待尾分钟日历确认")
    feed = db.info.get("simulation_feed")
    if feed is not None and db.get_bind().dialect.name == "sqlite":
        from ..storage import CompositeRevision

        revision = db.get(CompositeRevision, source.revision_id)
        symbol = revision.rules.get("symbol") if revision else None
        tail = feed.minutes.get(symbol, {}).get(last[0])
        if (not tail or (tail.get("start"), tail.get("end")) != last or last[1] > feed.at
                or tail.get("session_conflict") or not (
                    tail.get("synthetic") or (tail.get("complete") and tail.get("source_confirmed")))):
            fail("ANALYSIS_INPUT_PENDING", "等待收盘尾分钟确认")
        return
    try:
        page = read_window(db, source.composite_id, "M1", *last,
                           revision_id=source.revision_id,
                           input_revision=bar.get("input_revision", sample.get("input_revision")))
    except ValueError:
        fail("ANALYSIS_INPUT_PENDING", "等待尾分钟行情版本确认")
    if not any(b["complete"] and not b.get("session_conflict") and
               (b["start"], b["end"]) == last for b in page["bars"]):
        fail("ANALYSIS_INPUT_PENDING", "等待收盘尾分钟确认")


def history_changed(db, source, signal, check):
    if not getattr(source, "points", None) or "input_revision" not in signal:
        return check["history_revision"] != signal["history_revision"]
    if check["input_revision"] == signal["input_revision"]:
        return (check["history_revision"] != signal["history_revision"]
                or check["algorithm"] != signal["algorithm"])
    from .quality_watch import changed_before
    return (check["revision_id"] != signal["revision_id"]
            or check["history_version_id"] != source.history_version_id
            or check["algorithm"] != signal["algorithm"]
            or changed_before(db, source, signal["input_revision"], check["input_revision"],
                              signal["observed_at"]))


def observe(db, acct, plan, spec, step, started, at):
    from sqlalchemy import select

    from ..capabilities.context import CapabilityError
    from . import models as m
    from .inputs import candle_capture_bar
    from .pending_entry import _state
    from .service import event

    if step.intent.order_type not in {"buy", "sell"} or db.scalar(select(m.Command.id).where(
            m.Command.plan_id == plan.id, m.Command.version == plan.approved_version,
            m.Command.step_id == step.id)):
        return
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
    evidence = row.evidence if row else {}
    source = step.condition.signal
    signal = evidence.get("frozen_trigger")
    if source.quality:
        from .quality_watch import observe_entry
        signal = observe_entry(db,acct,plan,spec,step,started,at,evidence)
        if not signal:
            return
    if not signal:
        cursor = evidence.get("cursor", started)
        if at < evidence.get("next_check", 0):
            return
        evaluation = {}
        end = None
        try:
            for left, end in periods(db, source, cursor, at):
                sample = candle_capture_bar(db, source, left, at=at)
                if sample["bar"]["end"] != end:
                    fail("ANALYSIS_INPUT_PENDING", "等待正确周期收盘")
                if source.points:
                    require_close_tail(db, source, sample)
                level, cross = step.intent.price, {}
                if source.basis != "price":
                    if source.points:
                        from .order_target import contract
                        prior, current, baseline, level = trend_cross(
                            db, source, step.intent.symbol, end, at, contract(acct, step.intent))
                    else:
                        prior, current, baseline, level = curve(db, source, step.intent.symbol, end)
                    if source.points:
                        require_close_tail(db, source, {**sample, "bar": prior})
                    if baseline is None or current["start"] != left or current["close"] != sample["bar"]["close"]:
                        fail("ANALYSIS_INPUT_PENDING", "等待一致的穿越前值")
                    cross = {"previous": str(prior["close"]), "prior_level": str(baseline)}
                signal = freeze(sample["bar"], level, source.direction, sample["atr"], trend=bool(source.points), **cross,
                                started=started, cutoff=spec.entry_deadline, window_ms=source.window_minutes * 60000)
                from .market_decisions import close_result
                close_result(db, acct, plan, step, source, at,
                             min(spec.entry_deadline, end + source.window_minutes * 60000),
                             sample, level, signal, **cross)
                cursor = end
                evaluation = dict(evaluated_close=end, evaluated_price=str(sample["bar"]["close"]),
                                  evaluated_level=str(level), evaluated_at=at)
                if signal:
                    signal.update(revision_id=source.revision_id, history_revision=sample["history_revision"], **cross)
                    if source.points:
                        signal.update(input_revision=sample["input_revision"], algorithm=sample["algorithm"])
                    break
        except CapabilityError as error:
            # A missing close cannot authorize a trade. Once its window expires,
            # advance to the next independent crossing and keep the skipped close visible.
            deadline = min(spec.entry_deadline, end + source.window_minutes * 60000) if end else None
            if deadline and source.points:
                from .market_decisions import record
                record(db, acct, plan, step, source, at, end, deadline,
                       "missed" if at >= deadline else "waiting",
                       dict(code=error.code, reason=error.message))
            if deadline and source.points and error.code == "ANALYSIS_INPUT_PENDING" and at >= deadline:
                evaluation.update(skipped_close=end, skipped_reason=error.message)
                cursor = end
            _state(db, plan, step, {**evaluation, "cursor": cursor, "input_waiting": error.code,
                                    "input_reason": error.message, "next_check": min(at + 5000, deadline) if deadline and deadline > at else at + 5000})
            return
        from .candle_capture import capture_period
        _state(db, plan, step, {**evaluation, "cursor": cursor, "input_waiting": None, "input_reason": None, "frozen_trigger": signal,
                                 "next_check": capture_period(at, source.timeframe, source.calendar)[1]})
        db.flush()
    if signal and step.initial_stop_v1 and not evidence.get("frozen_stop") and at<signal["execution_deadline"]:
        from .candle_stop import resolve_entry
        try:
            resolve_entry(db,acct,plan,step,at,signal)
            _state(db, plan, step, {"input_waiting": None, "input_reason": None})
        except CapabilityError as error:
            _state(db,plan,step,{"input_waiting":error.code,"input_reason":error.message})
    if signal and at >= signal["execution_deadline"]:
        if source.quality:
            _state(db,plan,step,dict(quality_reason="ENTRY_WINDOW_MISSED",quality_review=False,next_check=None,checked_at=at))
        plan.state = "expired"
        event(db, acct, "plan_expired", {"reason": "ENTRY_WINDOW_MISSED",
              "message": evidence.get("input_reason"), "deadline": signal["execution_deadline"]}, plan_id=plan.id,
              key=f"signal-expired:{plan.id}:{plan.approved_version}")


def verify_offset(db, source, at):
    from .inputs import candle_capture_bar

    old = source.reference
    if not old:
        fail("ANALYSIS_INPUT_PENDING", "缺少获批的 ATR 参考柱")
    check = candle_capture_bar(db, source, old.start, at=at, atr_period=source.offset_atr_period or 14)
    if old.evidence:
        # Appended candles can advance the job/revision without changing this prefix.
        current = offset_evidence(check, source.offset_atr_period or 14)
        if any(current[k] != getattr(old.evidence, k) for k in ("algorithm", "period", "end", "candle_digest")):
            fail("SOURCE_BINDING_CHANGED", "ATR 算法或参考柱已变化，请重新审阅")
    if Decimal(check["atr"]) != Decimal(old.atr) or str(check["history_revision"]) != old.history_revision:
        fail("SOURCE_BINDING_CHANGED", "已冻结 ATR 依据发生变化，请重新审阅")


def verify_source(db, acct, step, at, signal=None):
    """Check Bid against Bid even for buys. Execution uses the actual Ask separately."""
    from ..composite_quotes import sampled_observation
    from ..storage import CompositeRevision
    from . import btc_feed
    from .inputs import candle_capture_bar, observation

    source = step.condition.signal or step.condition.capture
    if getattr(source,"quality",None):
        from .entry_quality import require_grant
        require_grant(db,acct,step,at)
    require_admission(db, acct, step)
    quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
    if not quote or not 0 <= at - quote["observed_at"] <= 15000:
        fail("QUOTE_STALE", "等待执行报价")
    if source.composite_id.startswith(btc_feed.PREFIX):
        if source.composite_id != btc_feed.PREFIX + acct.id:
            fail("SOURCE_BINDING_CHANGED", "行情账户不一致")
        sample = btc_feed.sample(db, source, at)
        bid = sample["quote"]
    else:
        revision = db.get(CompositeRevision, source.revision_id)
        if not revision or revision.mapping_id != source.mapping_id or revision.history_version_id != source.history_version_id:
            fail("SOURCE_BINDING_CHANGED", "行情绑定已变更")
        live, _ = observation(db, revision, at)
        sample = sampled_observation(live)
        if not sample or not live.get("confirmed_tail_ready") or not 0 <= at - sample["observed_at"] <= 15000:
            fail("ANALYSIS_INPUT_PENDING", "等待自建行情")
        bid = str(sample["value"])
    if abs(Decimal(bid) - Decimal(quote["bid"])) > Decimal(step.intent.max_deviation):
        fail("SOURCE_NOT_READY", "自建与执行报价偏差过大")
    if getattr(source, "reference", None):
        verify_offset(db, source, at)
    if signal:
        if step.condition.capture and source.trigger == "close":
            verify_capture_reference(db, source, signal, at)
        if getattr(source,"quality",None):
            from .quality_watch import verify_frozen
            verify_frozen(db,step,signal,at)
            return {"source_bid": bid, "broker_bid": quote["bid"], "observed_at": sample["observed_at"]}
        elif getattr(source, "basis", "price") != "price":
            if source.points:
                from .order_target import contract
                prior, _, baseline, level = trend_cross(
                    db, source, step.intent.symbol, signal["observed_at"], at, contract(acct, step.intent))
            else:
                prior, _, baseline, level = curve(db, source, step.intent.symbol, signal["observed_at"])
            if str(level) != signal["threshold"] or str(baseline) != signal["prior_level"] or str(prior["close"]) != signal["previous"]:
                fail("SOURCE_BINDING_CHANGED", "穿越依据已变更")
        check = candle_capture_bar(db, source, signal["start"], at=at)
        if getattr(source, "points", None):
            from .managed_exit import confirmed_observation
            if not confirmed_observation(check["bar"], at) or check["bar"]["end"] != signal["observed_at"]:
                fail("SOURCE_BINDING_CHANGED", "触发柱已失去确认")
        if (history_changed(db, source, signal, check) or Decimal(check["atr"]) != Decimal(signal["atr14"])
                or Decimal(str(check["bar"]["close"])) != Decimal(signal["close"])):
            fail("SOURCE_BINDING_CHANGED", "已确认信号依据发生变化")
    return {"source_bid": bid, "broker_bid": quote["bid"], "observed_at": sample["observed_at"]}


def capture_offset_sample(db, source, sample, at):
    """Bind optional ATR to the exact reference candle, never to the signal candle."""
    from .inputs import candle_capture_bar
    opt = getattr(source, "entry_offset_v1", None)
    if not opt or not opt.enabled or opt.period == 14:
        return {}
    bar = sample["bar"]
    extra = candle_capture_bar(db, source, bar["start"], at=at, atr_period=opt.period)
    if (any(extra.get(k) != sample.get(k) for k in ("history_revision", "revision_id", "history_version_id"))
            or any(extra["bar"].get(k) != bar.get(k) for k in
                   ("start", "end", "open", "high", "low", "close", "complete", "source_confirmed", "session_conflict"))):
        fail("SOURCE_BINDING_CHANGED", "回撤偏移与参考柱不一致")
    return {"offset_atr": extra["atr"], "offset_evidence": offset_evidence(extra, opt.period)}


def verify_capture_offset(db, source, current, prior, at):
    if getattr(source, "entry_offset_v1", None):
        check_capture_reference(prior, {**current, **capture_offset_sample(db, source, current, at)})


def check_capture_reference(prior, sample):
    """Recheck the same confirmed candle even if price, SL and ATR did not move."""
    from decimal import InvalidOperation

    def reference(s):
        bar = s.get("reference_bar") or s["bar"]
        if (not bar.get("complete") or not bar.get("source_confirmed") or bar.get("session_conflict")
                or bar["end"] <= bar["start"]):
            fail("SOURCE_BINDING_CHANGED", "原回撤参考柱已失去确认")
        return (s["revision_id"], s.get("history_version_id"), s["history_revision"],
                bar["start"], bar["end"], Decimal(s.get("atr14") or s["atr"]),
                Decimal(str(bar["open"])) if "open" in bar else None,
                *(Decimal(str(bar[k])) for k in ("high", "low", "close")))

    try:
        if reference(prior) != reference(sample):
            fail("SOURCE_BINDING_CHANGED", "同一回撤参考柱已修订")
        check_capture_evidence(prior, sample)
    except (InvalidOperation, KeyError, TypeError):
        fail("SOURCE_BINDING_CHANGED", "回撤参考依据不完整")


def check_capture_evidence(prior, sample):
    # New runs may include later bars without revising the approved sample.
    old, new = prior.get("offset_evidence"), sample.get("offset_evidence")
    if old is None and new is None:
        return
    if (not old or not new or not prior.get("offset_atr") or not sample.get("offset_atr")
            or Decimal(prior["offset_atr"]) != Decimal(sample["offset_atr"])
            or any(old.get(k) != new[k] for k in ("algorithm","period","end","candle_digest"))):
        fail("SOURCE_BINDING_CHANGED", "回撤入场偏移依据已变化")


def entry_buffer(source, sample, side, rule, entry):
    opt = getattr(source, "entry_offset_v1", None)
    if opt is None:
        return {}
    bar = sample.get("reference_bar") or sample["bar"]
    atr = (sample.get("atr14") or sample.get("atr")) if opt.period == 14 else sample.get("offset_atr")
    return {"entry_buffer": dict(**opt.model_dump(), reference_start=bar["start"], reference_end=bar["end"],
        base=bar["high" if side=="buy" else "low"], side=side, threshold=entry, tick=rule["tick_size"],
        atr=atr, evidence=sample.get("offset_evidence"))}


def capture_sample(step, rule, sample, *, estimate_at=None):
    if step.intent.entry_policy != "candle_capture_v2":
        return sample
    side = step.intent.order_type.split("_")[0]
    levels = capture_levels(sample["reference_bar"], sample["atr14"], side, rule, estimate_at=estimate_at,
            offset=getattr(step.condition.capture, "entry_offset_v1", None), offset_atr=sample.get("offset_atr"))
    return {**sample, **levels, **entry_buffer(step.condition.capture,sample,side,rule,levels["entry"])}


def observe_capture_close(db, acct, plan, spec, step, started, at, state):
    from .candle_capture import capture_period
    from .inputs import candle_capture_bar
    from .order_target import contract

    source = step.condition.capture
    side = step.intent.order_type.split("_")[0]
    direction = "above" if side == "buy" else "below"
    rule = contract(acct, step.intent)
    if at < state.get("next_check", 0):
        return
    cursor = state.get("cursor", started)
    for left, end in periods(db, source, cursor, at):
        prior = state.get("reference")
        if not prior:
            boundary = capture_period(left, source.timeframe, source.calendar)[0]
            recent = list(periods(db, source, boundary - 10 * 86400000, boundary))
            if not recent:
                fail("ANALYSIS_INPUT_PENDING", "等待前一根已确认柱")
            prior = candle_capture_bar(db, source, recent[-1][0], at=at)
        if state.get("reference") and getattr(source, "entry_offset_v1", None):
            # The previous signal bar has now become the threshold reference.
            current = candle_capture_bar(db, source, prior["bar"]["start"], at=at)
            check_capture_reference(prior, current)
        prior = {**prior, **capture_offset_sample(db, source, prior, at)}
        levels = capture_levels(prior["bar"], prior["atr"], side, rule,
                                offset=getattr(source, "entry_offset_v1", None), offset_atr=prior.get("offset_atr"))
        levels.update(entry_buffer(source,prior,side,rule,levels["entry"]))
        sample = candle_capture_bar(db, source, left, at=at)
        signal = freeze(sample["bar"], levels["entry"], direction, sample["atr"],
                        started=started, cutoff=spec.entry_deadline, window_ms=300000)
        if signal and (step.initial_stop_v1 or step.capture_fixed_sl):
            from .candle_stop import for_step
            root=for_step(db,acct,step,at,signal_at=end)
            levels.update(initial_sl=root["sl"],stop_evidence=root)
        from .market_decisions import close_result
        close_result(db, acct, plan, step, source, at, min(spec.entry_deadline, end + 300000),
                     sample, levels["entry"], signal, reference_start=prior["bar"]["start"],
                     initial_sl=levels["initial_sl"], **entry_buffer(source,prior,side,rule,levels["entry"]))
        state.update(cursor=end, reference=sample)
        if signal:
            signal.update(history_revision=sample["history_revision"], revision_id=source.revision_id,
                          source=prior, **levels)
            state.update(frozen_trigger=signal, status="confirmed_close", initial_sl=levels["initial_sl"],
                         entry=levels["entry"], reference_start=prior["bar"]["start"])
            break
    state.pop("input_waiting", None)
    state["next_check"] = capture_period(at, source.timeframe, source.calendar)[1]


def sma_pair(bars, period=20):
    from ..chart_indicators import calculate

    if len(bars) < period+1:
        fail("ANALYSIS_INPUT_PENDING", f"等待 SMA{period} 连续两个有效值")
    outputs = calculate(bars[-period-1:], {"name": "SMA", "params": {"period": period}})["series"][0]["values"]
    if any(row["value"] is None for row in outputs[-2:]):
        fail("ANALYSIS_INPUT_PENDING", "均线输入不连续")
    # Preserve shared indicator gap checks, but compare exact decimal prices.
    closes = [Decimal(str(bar["close"])) for bar in bars[-period-1:]]
    return sum(closes[:-1]) / period, sum(closes[1:]) / period


def curve(db, source, symbol, at, *, scoped=False):
    from .managed_exit import candles, candles_covering, trend_price

    bars = (candles_covering(db, source, symbol, at, source.points[0].start) if source.points
            else candles(db, source, symbol, at, 22)[-21:])
    # Legacy approvals keep their full-page gate. A scoped trend still needs
    # every scheduled bar from its first anchor, including both anchors.
    if scoped and source.points:
        bars = [b for b in bars if b["start"] >= source.points[0].start]
        if not bars or bars[0]["start"] != source.points[0].start:
            fail("DRAWING_BINDING_CHANGED", "趋势线起点不在已确认行情中")
        if any(b["end"] <= b["start"] or b["end"] > at for b in bars) or any(
                a["end"] > b["start"] for a, b in zip(bars, bars[1:])):
            fail("ANALYSIS_INPUT_PENDING", "趋势线区间存在重复或乱序 K 线")
    if len(bars) < 2 or any(not b.get("complete") or not b.get("source_confirmed")
            or b.get("session_conflict") for b in bars):
        fail("ANALYSIS_INPUT_PENDING", "等待完整连续的确认行情")
    if source.points:
        bars = [b for b in bars if b["start"] >= source.points[0].start]
    if len(bars) < 2 or any(a["end"] != b["start"] and next(periods(db, source, a["end"], b["start"]), None)
                             for a, b in zip(bars, bars[1:])):
        fail("ANALYSIS_INPUT_PENDING", "趋势线或指标区间缺柱")
    if source.points:
        value = trend_price(bars, source.points)
        previous = trend_price(bars[:-1], source.points) if bars[-2]["start"] >= source.points[1].start else None
    else:
        previous, value = sma_pair(bars)
    return bars[-2], bars[-1], previous, value


def summary(spec):
    """Project the saved rule without consulting a quote or changing its digest."""
    if spec.get("schema_version") != 2 or spec.get("split_entry") or not spec.get("steps"):
        return None
    step = spec["steps"][0]
    intent = step["intent"]
    if step.get("module") != "entry" or intent["action"] != "open":
        return None
    condition = step.get("condition") or {}
    capture, signal = condition.get("capture"), condition.get("signal")
    kind = intent["order_type"]
    side = kind.split("_")[0]
    action = "买入" if side == "buy" else "卖出"
    source = capture or signal or {}
    frame = source.get("timeframe")
    basis = "capture" if capture else source.get("basis", "price")
    close = capture.get("trigger") == "close" if capture else bool(signal and kind in {"buy", "sell"})
    if capture:
        opt = capture.get("entry_offset_v1") or dict(enabled=True, multiplier="0.3", period=14)
        level = "前高" if side == "buy" else "前低"
        if opt["enabled"]:
            level += (" + " if side=="buy" else " − ") + f"{opt['multiplier']} ATR{opt['period']}"
        trigger = ("收盘高于" if side == "buy" else "收盘低于") if close else "滚动挂单"
    elif close:
        above = signal["direction"] == "above"
        if basis == "price":
            level = intent["price"]
            trigger = "收盘高于" if above else "收盘低于"
        else:
            level = "趋势线" if basis == "trend" else "SMA20"
            trigger = "收盘上穿" if above else "收盘下穿"
    elif signal and signal.get("trend_pending_v1"):
        above = signal["direction"] == "above"
        level = "趋势线"
        trigger = "滚动挂单 " + kind.replace("_", " ").title()
    elif kind in {"buy_limit", "buy_stop", "sell_limit", "sell_stop"}:
        level = intent["price"]
        trigger = {"buy_limit": "Buy Limit", "buy_stop": "Buy Stop", "sell_limit": "Sell Limit", "sell_stop": "Sell Stop"}[kind]
    else:
        return None
    execution = "市价" if close else "券商触价"
    if basis == "trend" and signal.get("multiplier"):
        level += (" + " if above else " − ") + f"{signal['multiplier']} × ATR{signal.get('offset_atr_period') or 14}"
    elif signal and signal.get("multiplier") and signal.get("offset_atr_period"):
        level += f"（{signal['multiplier']} × ATR{signal.get('offset_atr_period') or 14}）"
    if rolling := (signal or {}).get("trend_pending_v1"):
        action += " · " + {"wait": "等待重新满足", "end": "错过即结束",
                         "chase": f"最多追入 {rolling.get('max_chase_r')}R，{rolling.get('window_minutes')} 分钟"}[rolling["missed"]]
        if invalid := rolling.get("invalidation"):
            when = "盘中" if invalid["confirmation"] == "touch" else invalid["timeframe"] + " 收盘"
            action += f" · {when}{'≥' if invalid['direction'] == 'above' else '≤'}{invalid['price']} 失效"
    quality = source.get("quality")
    return dict(**({"quality":quality} if quality else {}),basis=basis, side=side, symbol=intent["symbol"], timeframe=frame,
                trigger="close" if close else "intrabar", deadline=spec.get("entry_deadline"),
                text=f"{frame+' ' if frame else ''}{trigger} {level} · {execution}{action}")


def check_pending_side(payload, quote, at):
    from .domain import FRESH_MS

    kind = payload["order_type"]
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE", "等待券商报价")
    market = Decimal(quote["ask" if kind.startswith("buy") else "bid"])
    target = Decimal(payload["price"])
    if ((kind in {"buy_limit", "sell_stop"} and market <= target)
            or (kind in {"buy_stop", "sell_limit"} and market >= target)):
        fail("ENTRY_LEVEL_PASSED", "报价已到达或越过挂单价，请重新审阅")


def verify_capture_reference(db, source, signal, at):
    """A corrected A can invalidate the approved entry and SL even if C did not change."""
    from .inputs import candle_capture_bar

    reference = signal["source"]
    bar = reference["bar"]
    current = candle_capture_bar(db, source, bar["start"], at=at)
    verify_capture_offset(db, source, current, reference, at)
    if (current["history_revision"] != reference["history_revision"]
            or Decimal(current["atr"]) != Decimal(reference["atr"])
            or any(Decimal(str(current["bar"][k])) != Decimal(str(bar[k])) for k in ("low", "high"))):
        fail("SOURCE_BINDING_CHANGED", "回撤参考柱已修订，请重新审阅入场和止损")
