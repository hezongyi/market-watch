"""A Stop may become a market order only after an observed broker crossing."""

from decimal import ROUND_FLOOR
from decimal import Decimal as D

from .domain import FRESH_MS, fail


def observe(acct, prep, step, payload, tick, at, start, passed):
    policy = step.condition.signal.trend_pending_v1
    snap = acct.snapshot
    symbol = payload["symbol"]
    tape = snap.get("opening_tapes", {}).get(symbol) or {}
    quote = snap["quotes"][symbol]
    old = prep.value.get("rolling_path") or {}
    ticks = tape.get("ticks") or []
    flags = tape.get("tradable") or []
    generation = acct.generation
    direction = 1 if payload["order_type"] == "buy_stop" else -1
    index = 2 if direction == 1 else 1
    level, stop = D(payload["price"]), D(payload["sl"])
    frozen = old.get("window")
    if frozen:
        if at >= frozen:
            fail("TREND_MISSED", "追入窗口已结束")
        # Recheck the original crossing, even after the next projection or stop update.
        level, stop, start = D(old["price"]), D(old["sl"]), old["start"]
        passed = direction * (D(quote["ask" if direction == 1 else "bid"]) - level) >= 0

    def save(path):
        prep.value = {**prep.value, "rolling_path": path}

    def uncertain():
        save({})
        if frozen:
            fail("ENTRY_LEVEL_PASSED", "追入证据中断，等待回到可挂单侧")
        if passed:
            fail("ENTRY_LEVEL_PASSED", "等待重新回到挂单侧")

    if (
        not snap.get("trend_guard_v1")
        or not snap.get("opening_agent_v2")
        or not tape.get("bounded_market")
        or not ticks
        or len(flags) != len(ticks)
        or not flags[-1]
        or not tape.get("since")
        or tape["since"] > ticks[-1][0]
        or not 0 <= at - ticks[-1][0] <= FRESH_MS
        or ticks[-1][0] > snap["captured_at"]
        or any(D(ticks[-1][i]) != D(quote[k]) for i, k in ((1, "bid"), (2, "ask")))
    ):
        return uncertain()
    seq = tape["sequence"]
    same = (
        old
        and old["generation"] == generation
        and old["epoch"] == tape["epoch"]
        and old["start"] == start
        and D(old["price"]) == level
    )
    if not passed and not same:
        if frozen:
            fail("TREND_MISSED", "追入期间价格已返回")
        save(
            dict(
                epoch=tape["epoch"],
                generation=generation,
                cursor=seq,
                tail=list(ticks[-1]),
                price=payload["price"],
                sl=payload["sl"],
                start=start,
            )
        )
        return None
    base = seq - len(ticks)
    if (
        not old
        or old["generation"] != generation
        or old["epoch"] != tape["epoch"]
        or old["start"] != start
        or D(old["price"]) != level
        or D(old["sl"]) != stop
        or not base < old["cursor"] <= seq
        or direction * (level - stop) <= 0
    ):
        return uncertain()
    offset = old["cursor"] - base - 1
    if list(ticks[offset]) != old["tail"] or ticks[offset][0] < max(
        start, prep.value.get("resumed_at") or prep.value["started_at"]
    ):
        return uncertain()
    allowed = (abs(level - stop) * D(policy.max_chase_r) / tick).to_integral_value(
        rounding=ROUND_FLOOR
    ) * tick
    if frozen and old.get("limit"):
        allowed = min(allowed, direction * (D(old["limit"]) - level))
    window = frozen
    previous = ticks[offset][0]
    for i in range(offset, len(ticks)):
        if frozen and i == offset and not old.get("touched_at"):
            # Legacy frozen paths retain a pre-crossing cursor. Replay it in full.
            window = None
        stamp, bid, ask = ticks[i]
        bid, ask = D(bid), D(ask)
        if (
            not flags[i]
            or not previous <= stamp <= previous + FRESH_MS
            or not 0 < bid <= ask
            or ask - bid > D(payload["max_spread"])
        ):
            return uncertain()
        previous = stamp
        distance = direction * (D(ticks[i][index]) - level)
        if distance >= 0 and not window:
            window = stamp + policy.window_minutes * 60000
        if window and (distance < 0 or distance > allowed or at >= window):
            fail("TREND_MISSED", "追入价格返回、超限或超时")
    if not passed and not window and not frozen:
        save(dict(old, cursor=seq, tail=list(ticks[-1])))
        return None
    if not window or (frozen and window != frozen):
        return uncertain()
    save(
        dict(
            old,
            window=window,
            cursor=seq,
            tail=list(ticks[-1]),
            touched_at=window - policy.window_minutes * 60000,
            risk=str(abs(level - stop)),
            limit=format(level + direction * allowed, "f"),
        )
    )
    market = D(ticks[-1][index])
    remaining = min(D(payload["max_deviation"]), allowed - direction * (market - level))
    if remaining < tick:
        fail("TREND_MISSED", "追入偏离不足一个最小变动单位")
    payload.pop("pending_until")
    payload.update(
        order_type=payload["order_type"].split("_")[0],
        price=format(market, "f"),
        max_deviation=format(remaining, "f"),
    )
    return dict(
        window=window,
        guard=dict(
            epoch=tape["epoch"],
            cursor=seq,
            branch="market",
            price=format(level, "f"),
            limit=format(level + direction * allowed, "f"),
            boundary="0",
        ),
    )
