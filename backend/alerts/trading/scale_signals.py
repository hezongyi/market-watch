"""One observation state per approved scale policy. Pure transitions also drive replay."""

from decimal import Decimal as D

from .domain import fail
from .scale_math import fmt, levels


def held_price(quote, d):
    mark = quote.get("bid" if d == 1 else "ask")
    if not mark or D(mark) <= 0:
        fail("ANALYSIS_INPUT_PENDING", "等待持仓侧自建报价")
    return D(mark)


def direction(step):
    return 1 if step.intent.order_type == "buy" else -1


def stop(state, reason, at):
    state.setdefault("stopped", dict(reason=reason, at=at))
    state.pop("candidate", None)


def finish(state, mode, at, reason):
    """Settling one opportunity never consumes a long-lived parent rule."""
    slot = state.pop(mode, {})
    if (state.get("resize_for") or [None])[0] == mode:
        state.pop("resize_cursor", None)
        state.pop("resize_for", None)
        state.pop("resize_batch", None)
    if mode == "daily":
        state["closed_day"] = slot.get("day", state.get("day"))
    elif mode == "once":
        state["once_done"] = True
    else:
        state["repeat_from"] = at
    if (state.get("candidate") or {}).get("mode") == mode:
        state.pop("candidate")
    result = dict(mode=mode, at=at, reason=reason)
    if mode == "daily" and slot.get("target"):
        result.update(day=slot.get("day"), target=slot["target"])
        if reason == "SCALE_GAP" and state.get("last") and state.get("sizes"):
            result.update(last=state["last"], gap=state["sizes"]["gap"])
    state["last_result"] = result


def rollover_allowed(state, step, request, at):
    """Called only after positive evidence of cancellation without a fill."""
    return (
        request["mode"] == "once"
        and bool(step.condition.scale.daily)
        and request["kind"] == "stop"
        and request["deadline"] == state.get("day_end")
        and at >= request["deadline"]
        and state.get("cancel") in {None, "EXPIRED"}
        and state.get("once", {}).get("start") == request["opportunity"]
        and not state["once"].get("frozen")
        and not any(state.get(k) for k in ("stopped", "gap_since", "paused", "interrupted", "once_done"))
    )


def resume(state, at):
    state.pop("resize_cursor", None)
    state.pop("resize_for", None)
    state.pop("resize_batch", None)
    for mode in ("once", "repeat", "daily"):
        slot = state.get(mode, {})
        if slot.get("frozen") or (mode == "daily" and slot):
            finish(state, mode, at, "PAUSED")
        else:
            state.pop(mode, None)
    state.pop("candidate", None)
    state["since"] = at
    state["repeat_from"] = at


def watch_quote(state, step, anchor, quote, protected):
    d = direction(step)
    policy = step.condition.scale
    at = quote["observed_at"]
    if at < state["since"] or at < state.get("observed", 0):
        return
    mark = held_price(quote, d)
    state["observed"] = at
    if policy.stop_at and d * (mark - D(policy.stop_at)) >= 0:
        stop(state, "STOP_PRICE", at)
        return
    if state.get("paused") or state.get("stopped"):
        return
    if policy.once and not state.get("once_done") and "started" not in state:
        start = D(anchor["open_price"])
        distance = D(policy.once.distance)
        if policy.once.unit == "r":
            basis = anchor.get("risk_sl", anchor["sl"])
            if not basis or d * (start - D(basis)) <= 0:
                fail("ORIGINAL_R_UNKNOWN", "请核对首仓风险")
            distance *= d * (start - D(basis))
        if d * (mark - start) >= distance:
            state["started"] = at
    if not step.requires_break_even or protected:
        state.setdefault("eligible", at if step.requires_break_even else state["since"])
    else:
        state.pop("eligible", None)
        for key in ("once", "repeat"):
            if state.get(key, {}).get("frozen"):
                finish(state, key, at, "BREAK_EVEN_REQUIRED")
            else:
                state.pop(key, None)
    once = state.get("once", {})
    if once.get("target") and not once.get("frozen") and policy.once.confirmation == "intrabar":
        signal = quote.get("ask" if d == 1 else "bid")
        if not signal:
            fail("ANALYSIS_INPUT_PENDING", "等待突破侧自建报价")
        target = once["target"]
        if at >= target["end"] and d * (D(signal) - D(target["price"])) >= 0:
            once["frozen"] = dict(
                at=at, center=target["price"], atr=target["atr"], deadline=at + 300000
            )


def candle(state, step, mode, bar, atr, tick):
    """Consume only ordered completed bars. Compare C against the previous, already frozen A."""
    policy = step.condition.scale
    d = direction(step)
    if mode == "once" and ("started" not in state or state.get("once_done")):
        return
    if "eligible" not in state or state.get("stopped") or state.get("paused"):
        return
    if not bar.get("source_confirmed") or not bar.get("complete") or bar.get("session_conflict"):
        fail("ANALYSIS_INPUT_PENDING", "等待确认柱")
    slot = state.setdefault(mode, {})
    if slot.get("frozen") or bar["end"] <= slot.get("end", 0):
        return
    since = max(
        state["since"],
        state["eligible"],
        state.get("started" if mode == "once" else "repeat_from", 0),
    )
    close = D(str(bar["close"]))
    previous = slot.get("close")
    slot.update(close=str(close), end=bar["end"])
    if bar["start"] < since or previous is None:
        return
    target = slot.get("target")
    intrabar = mode == "once" and policy.once.confirmation == "intrabar"
    if not target and d * (close - D(previous)) >= 0:
        return
    if target and not intrabar and d * (close - D(target["price"])) > 0:
        slot["frozen"] = dict(
            at=bar["end"], center=str(close), atr=str(atr), deadline=bar["end"] + 300000
        )
        return
    slot.setdefault("start", bar["start"])
    slot["target"] = levels(bar, atr, d, "breakout", tick, fixed=policy.fixed_sl, defer_stop=bool(policy.initial_stop_v1))


def daily(state, step, data, tick):
    day = data["current_bar_start"]
    if day < state["since"] or state.get("closed_day", -1) >= day:
        return
    if state.get("daily", {}).get("day") == day:
        return
    policy = step.condition.scale
    target = levels(
        data["reference_bar"],
        data["atr14"],
        direction(step),
        policy.daily,
        tick,
        D(policy.offset),
        D(policy.fraction),
        policy.fixed_sl,
        defer_stop=bool(policy.initial_stop_v1),
    )
    state["daily"] = dict(day=day, start=day, end=data["current_bar_end"], target=target)


def choose(state, step, at, until):
    policy = step.condition.scale
    if state.get("stopped") or state.get("paused") or "eligible" not in state:
        return None
    proposals = []
    for rank, mode in enumerate(("once", "daily", "repeat")):
        slot = state.get(mode, {})
        if mode == "repeat" and "sizes" in state and not state["sizes"].get("next_lots"):
            continue
        target = slot.get("target")
        if not target:
            continue
        frozen = slot.get("frozen")
        if frozen:
            if at >= min(frozen["deadline"], until):
                finish(state, mode, at, "WINDOW_MISSED")
                continue
            if (
                mode == "once"
                and policy.once.confirmation == "intrabar"
                and not policy.once.catch_up
            ):
                finish(state, mode, at, "NO_CATCH_UP")
                continue
            candidate = dict(
                kind="market",
                signal=frozen,
                at=frozen["at"],
                deadline=min(until, frozen["deadline"]),
            )
        elif mode == "daily":
            candidate = dict(
                kind="limit" if policy.daily == "limit" else "stop",
                at=slot["day"],
                deadline=min(until, slot["end"]),
            )
        elif mode == "once" and policy.once.confirmation == "intrabar":
            candidate = dict(kind="stop", at=target["end"], deadline=until)
        else:
            continue
        if policy.daily:
            candidate["deadline"] = min(candidate["deadline"], state["day_end"])
            if state.get("filled_day") == state["day"]:
                finish(state, mode, at, "DAILY_LIMIT")
                continue
        if at >= candidate["deadline"]:
            finish(state, mode, at, "EXPIRED")
            continue
        candidate.update(mode=mode, target=target, opportunity=slot["start"])
        proposals.append((candidate["at"], rank, candidate))
    active = (state.get("pending") or {}).get("mode")
    winner = None
    for _, _, item in sorted(proposals):
        if (active and active != item["mode"]) or winner:
            finish(state, item["mode"], at, "GROUP_RESERVED")
        else:
            winner = item
    return winner


_CURRENCIES = frozenset(
    "USD EUR GBP JPY CHF CAD AUD NZD SEK NOK DKK SGD HKD CNH CNY MXN ZAR TRY PLN CZK HUF THB INR ILS RUB BRL".split()
)


def daily_skip(symbol, result):
    if result.get("reason") == "SCALE_GAP" and result.get("gap") and result.get("target"):
        distance = abs(D(result["target"]["price"]) - D(result["last"]))
        gap = D(result["gap"])
        unit = " 价差"
        pair = symbol.upper().replace("_", ".").replace("-", ".").split(".")[0]
        if pair[:3] in _CURRENCIES and pair[3:] in _CURRENCIES:
            factor = 100 if pair[3:] == "JPY" else 10000
            distance, gap, unit = distance * factor, gap * factor, " pip"
        return f"相隔 {fmt(distance)}{unit}，至少需要 {fmt(gap)}{unit}"
    return {
        "SCALE_LIMIT": "目标达到停止边界",
        "ENTRY_LEVEL_PASSED": "目标价已触及",
        "DAY_COVERAGE_UNKNOWN": "当日行情不完整",
        "PENDING_WINDOW_SHORT": "挂单剩余期限不足",
        "GROUP_RISK_LIMIT": "风险额度不足",
        "EMPTY_BODY": "上一日无实体",
        "REDUCTION": "优先减仓",
        "EXPIRED": "挂单已到期",
    }.get(result.get("reason"), "")


def describe(step, state):
    policy = step.condition.scale
    d = direction(step)
    prefix = step.intent.symbol + (" 多 · " if d > 0 else " 空 · ")
    if state.get("partial"):
        return prefix + f"已部分成交，余下 {state['partial']['remaining']} 手待核对，暂停加仓"
    if state.get("cancel"):
        return prefix + "核对加仓撤单，确认前不再挂单"
    if state.get("gap_since"):
        return prefix + "行情观察中断，请调整并重新审阅加仓授权"
    if state.get("interrupted"):
        return prefix + "加仓暂停，请核对行情和订单"
    if state.get("stopped"):
        result = state.get("last_result", {})
        if result.get("reason") == "PENDING_CHANGED":
            return prefix + "加仓挂单参数有变化，已撤单，请核对"
        if result.get("reason") == "PENDING_WINDOW_SHORT":
            return prefix + "模拟挂单期限不足十分钟，已跳过本次加仓"
        if state["stopped"]["reason"] == "ADD_LIMIT" and result.get("reason") == "REJECTED":
            code = result.get("broker_error")
            detail = f"（MT4 错误 {code}）" if code else ""
            return prefix + f"加仓被拒{detail}，本次不再重试"
        if (state["stopped"]["reason"] == "ADD_LIMIT" and result.get("reason") == "FILLED"
                and state.get("count") and state.get("used_lots")):
            return prefix + f"已加仓 {state['count']} 次，共 {fmt(D(state['used_lots']))} 手，已达上限"
        why = {
            "STOP_PRICE": "已触及 " + str(policy.stop_at),
            "ADD_LIMIT": "无剩余加仓空间",
            "ADD_EXPIRED": "已到截止时间",
            "FLATTEN": "已触发全平",
        }.get(state["stopped"]["reason"], "原仓不再可用")
        return prefix + why + "，停止加仓"
    if batch := state.get("batch"):
        pending_parts = [x["pending"] for x in batch["legs"] if x.get("pending")]
        total = len(batch["legs"][0]["request"]["amounts"])
        size = sum((D(x["lots"]) for x in pending_parts),D(0))
        outcome = "已触发，" if batch.get("triggered") else ""
        return prefix + outcome + f"券商已挂 {len(pending_parts)}/{total} 份，共 {fmt(size)} 手"
    if pending := state.get("pending"):
        tier = ""
        if pending.get("mode") in {"daily", "repeat"} and policy.ladder:
            tier = f"第 {state.get('index', 0) + 1}/{len(policy.ladder)} 档 · "
        side = "买入" if d > 0 else "卖出"
        return prefix + tier + f"已挂{side} {fmt(D(pending['lots']))} 手，等待 {fmt(D(pending['price']))}"
    if state.get("paused"):
        return prefix + "已暂停加仓"
    if state.get("status") == "waiting_break_even":
        return prefix + "等待原仓保本"
    if state.get("reason") in {"QUOTE_STALE", "ANALYSIS_INPUT_PENDING"}:
        return prefix + "等待自建行情核实"
    if policy.once and not state.get("once_done"):
        once = policy.once
        if not state.get("started"):
            return (
                prefix
                + f"原仓走出 {once.distance}"
                + ("R" if once.unit == "r" else " 价差")
                + f" 后等待 {once.timeframe} 回撤"
            )
        target = state.get("once", {}).get("target")
        wait = f"等待 {once.timeframe} 回撤"
        if target:
            side = "高于" if d > 0 else "低于"
            if once.confirmation == "close":
                wait = f"等 {once.timeframe} 收盘{side} {target['price']}"
            else:
                wait = f"等待突破 {target['price']}"
        return prefix + wait + f" · 按首仓 {fmt(D(once.ratio)*100)}% 加仓"
    size = state.get("sizes", {}).get("next_lots")
    tier = f"第 {state.get('index', 0) + 1} 档 {size} 手" if size else "等待核对可加手数"
    if policy.daily:
        text = ""
        if state.get("closed_day") is not None and state["closed_day"] == state.get("day"):
            result = state.get("last_result", {})
            if state.get("filled_day") == state["day"]:
                text = "今日已加仓 · "
            else:
                detail = daily_skip(step.intent.symbol, result) if result.get("mode") == "daily" else ""
                text = "今日跳过" + (f" · {detail}" if detail else "") + " · "
        action = "破位" if policy.daily == "breakout" else "回撤"
        return prefix + text + f"下个交易日{action} · {tier}"
    return prefix + f"等待 {policy.repeat} 回撤反转 · {tier}"
