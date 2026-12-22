"""Directional conditions over approved composite prices, trend lines and SMA9."""
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select

from ..storage import Preference
from . import managed_exit as exits
from . import models as m
from .domain import FRESH_MS, fail
from .entry_signal import confirmed, sma_pair
from .market_basis import level_quote


def admission_key(acct, revision, symbol, timeframe, use, confirmation):
    return f"oms-boundary:sma9_v1:{acct.id}:{revision}:{symbol}:{timeframe}:{use}:{confirmation}"


def catalog(db, acct, sources):
    keys = {admission_key(acct, source["revision_id"], symbol, frame, use, mode): (symbol, frame, use, mode)
            for symbol, source in sources.items() for frame in ("H4","D1")
            for use in ("protection","exit","defensive") for mode in ("touch","close")}
    result = {}
    for row in db.scalars(select(Preference).where(Preference.key.in_(list(keys)))):
        if all(row.value.get(k) for k in ("verified","receipt","replay")):
            symbol, frame, use, mode = keys[row.key]
            result.setdefault(symbol, []).append(f"{frame}:{use}:{mode}")
    return result


def require(db, acct, step):
    trigger = step.condition.managed_exit
    if trigger and trigger.boundary and trigger.boundary.basis == "sma9_v1":
        source = trigger.candle
        use = "defensive" if step.defensive else step.module
        key = admission_key(acct, source.revision_id, step.intent.symbol, source.timeframe,
                            use, trigger.boundary.confirmation)
        row = db.get(Preference, key)
        if not row or not all(row.value.get(k) for k in ("verified","receipt","replay")):
            fail("INDICATOR_UNVERIFIED","该用途尚未通过 SMA9 验收")


def crossing(mode, previous, current):
    if mode == "touch":
        return previous < 0 <= current
    if mode == "retest":
        return previous > 0 >= current
    return previous <= 0 < current


def advance(policy, state, *, started, bar, prior, level, live_level, previous, quote, side, elapsed):
    state = dict(state)
    direction = 1 if policy.direction == "above" else -1
    mode = policy.confirmation
    stamp = bar["end"]
    if state.get("expired"):
        return state, None
    if mode in {"close","retest"} and stamp > max(started, state.get("checked_bar",0)) and not state.get("armed"):
        state["checked_bar"] = stamp
        if policy.basis == "price":
            hit = direction * (Decimal(str(bar["close"]))-level) >= 0
        else:
            hit = previous is not None and confirmed(bar["close"], level, policy.direction,
                                                      previous=prior["close"], prior_level=previous)
        if hit:
            if mode == "close":
                return state, dict(observed_at=stamp, execution_deadline=stamp+1800000,
                                   price=str(bar["close"]), level=str(level))
            state.update(armed=stamp, last_at=stamp, last_price=str(bar["close"]))
    if mode == "close" or (mode=="retest" and not state.get("armed")):
        return state, None
    if mode == "retest" and elapsed >= policy.retest_bars:
        return {**state,"expired":True}, None
    if not quote or not quote.get(side):
        return state, None
    observed = quote["observed_at"]
    last = state.get("last_at")
    if observed < max(started, stamp) or last and observed <= last:
        return state, None
    price = Decimal(quote[side])
    continuous = last is not None and observed-last <= FRESH_MS
    if policy.basis == "sma9_v1" and state.get("sample_bar") != stamp:
        continuous = False
    old = Decimal(state.get("last_price", "0"))
    state.update(last_at=observed, last_price=str(price), sample_bar=stamp, level=str(live_level))
    if continuous and crossing(mode, direction*(old-live_level), direction*(price-live_level)):
        return state, dict(observed_at=observed, execution_deadline=observed+30000,
                           price=str(price), level=str(live_level), quote_side=side)
    return state, None


def observe(db, acct, plan, step, anchor, at, *, since=0):
    require(db, acct, step)
    trigger = step.condition.managed_exit
    source, policy = trigger.candle, trigger.boundary
    if not step.condition.market:
        fail("SOURCE_BINDING_CHANGED","缺少获批行情")
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
    state = row.evidence.get("boundary", {}) if row else {}
    if state.get("hit"):
        if at >= state["hit"]["execution_deadline"]:
            fail("EXIT_WINDOW_MISSED", "触发已超出授权窗口")
        return state["hit"]
    started = db.get(m.Revision, (plan.id, plan.approved_version)).approved_at
    started = max(started, since, anchor.get("filled_at_utc") or anchor.get("observation_floor") or 0)
    replay = step.exit_window_seconds and policy.confirmation in {"close","retest"}
    cursor = max(started, state.get("checked_bar",0))
    slots = list(exits.scheduled_bars(db, source, cursor, at)) if replay and not state.get("armed") else []
    if replay and policy.confirmation=="close" and not slots:
        return None
    bars = (exits.candles_covering(db, source, step.intent.symbol, at, trigger.points[0].start)
            if trigger.points else exits.candles_covering(db, source, step.intent.symbol, at, slots[0][0]-10*86400000)
            if slots else exits.candles(db, source, step.intent.symbol, at, 12))
    bar = exits.latest_complete_bar(db, source, bars, at)
    window = ([b for b in bars if b["start"] >= trigger.points[0].start] if trigger.points else bars[-10-len(slots):])
    if len(window)<2 or any(not b.get("complete") or not b.get("source_confirmed") or b.get("session_conflict")
                            for b in window) or any(
            a["end"] != b["start"] and next(exits.scheduled_bars(db, source, a["end"], b["start"]), None)
            for a,b in zip(window,window[1:])):
        fail("ANALYSIS_INPUT_PENDING","保护行情缺柱")
    if trigger.points:
        level = exits.trend_price(window, trigger.points)
        previous = exits.trend_price(window[:-1], trigger.points) if window[-2]["start"]>=trigger.points[1].start else None
        live_level = exits.trend_price(window+[dict(start=at,source_confirmed=True)], trigger.points)
    elif policy.basis == "sma9_v1":
        previous, level = sma_pair(window,9)
        live_level = level
    else:
        previous = level = live_level = Decimal(policy.price)
    quote = None
    if policy.confirmation != "close":
        from ..capabilities.context import CapabilityError
        try:
            quote = level_quote(db, acct, step, None, at)
        except CapabilityError as error:
            if error.code != "QUOTE_STALE":
                raise
    replayed, hit = state, None
    if slots:
        indices = {(b["start"],b["end"]):i for i,b in enumerate(window)}
        for slot in slots:
            index = indices.get(slot)
            if index is None or index < 1:
                fail("ANALYSIS_INPUT_PENDING","等待补齐平仓确认柱")
            if trigger.points:
                if window[index-1]["start"] < trigger.points[1].start:
                    continue
                prior_level = exits.trend_price(window[:index], trigger.points)
                close_level = exits.trend_price(window[:index+1], trigger.points)
            elif policy.basis == "sma9_v1":
                if index < 9:
                    fail("ANALYSIS_INPUT_PENDING","等待指标预热")
                prior_level, close_level = sma_pair(window[index-9:index+1],9)
            else:
                prior_level = close_level = level
            replayed, hit = advance(policy, replayed, started=started, bar=window[index], prior=window[index-1],
                                    level=close_level, live_level=close_level, previous=prior_level,
                                    quote=None, side=None, elapsed=0)
            if hit or replayed.get("armed"):
                break
    elapsed = sum(1 for _ in exits.scheduled_bars(db, source, replayed["armed"], at)) if replayed.get("armed") else 0
    if hit:
        new = replayed
        bar = window[index]
    else:
        new, hit = advance(policy, replayed, started=started, bar=bar, prior=window[-2], level=level,
                       live_level=live_level, previous=previous, quote=quote, elapsed=elapsed,
                       side="bid" if anchor["order_type"]=="buy" else "ask")
    if hit:
        if step.exit_window_seconds:
            hit["execution_deadline"] = hit["observed_at"] + step.exit_window_seconds * 1000
        if step.module=="add":
            hit["execution_deadline"] = hit["observed_at"] + 300000
        hit.update(source="boundary_v1", basis=policy.basis, confirmation=policy.confirmation,
                   revision_id=source.revision_id, timeframe=source.timeframe, bar_end=bar["end"])
        new["hit"] = hit
    if new != state:
        if not row:
            row = m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id, evidence={})
            db.add(row)
        row.evidence = {**row.evidence, "boundary":new}
        db.flush()
    if hit and at >= hit["execution_deadline"]:
        fail("EXIT_WINDOW_MISSED", "行情确认超窗")
    return hit


def tighten(db, acct, plan, step, pos, order, rule, identity, at):
    from decimal import ROUND_CEILING, ROUND_FLOOR

    from .domain import digest
    from .protection import side, stop_price
    from .service import event

    occurrence = digest([identity,"boundary"])
    key = "trail:" + occurrence
    if db.scalar(select(m.Event.id).where(m.Event.account_id==acct.id, m.Event.source_key==key)):
        return None
    hit = observe(db, acct, plan, step, pos.anchor, at)
    if not hit:
        return None
    policy = step.condition.managed_exit.boundary
    tick = Decimal(rule["tick_size"])
    sign = side(pos.anchor)
    if policy.stop == "lock":
        target = stop_price(SimpleNamespace(mode="lock",lock_r=policy.target), pos.anchor, order, rule)
    else:
        raw = Decimal(policy.target if policy.stop=="fixed" else pos.anchor["open_price"])
        target = tick * (raw/tick).to_integral_value(rounding=ROUND_FLOOR if sign==1 else ROUND_CEILING)
    evidence = dict(hit, parent_step=step.id, position_id=pos.id, occurrence=occurrence,
                    stop=format(target,"f"),previous_sl=order["sl"],tp=order["tp"])
    if Decimal(order["sl"])<=0:
        fail("STOP_REQUIRED","须核对券商止损")
    if sign*(target-Decimal(order["sl"])) <= 0:
        event(db,acct,"trail_preserved",evidence,key=key,plan_id=plan.id)
        exits.remember_trail(db,plan,step,{**evidence,"state":"preserved"})
        return None
    return evidence
