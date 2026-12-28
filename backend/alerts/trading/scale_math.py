"""Decimal-only scale-in calculations. No persistence, clock or broker calls."""

from decimal import ROUND_CEILING, ROUND_FLOOR
from decimal import Decimal as D

from .domain import fail


def fmt(x):
    return format(x.normalize(), "f") if x else "0"


def align(price, tick, up):
    return (price / tick).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR) * tick


def quantity(lots, rule):
    lots = align(lots, D(rule["lot_step"]), False)
    if not D(rule["lot_min"]) <= lots <= D(rule["lot_max"]):
        fail("LOT_STEP", "加仓量不满足合约最小或最大手数")
    return lots


def levels(bar, atr, d, mode, tick, offset=D("0.3"), fraction=D("0.5"), fixed=None, *, defer_stop=False):
    high, low, opening, close = (D(str(bar[k])) for k in ("high", "low", "open", "close"))
    atr = D(atr)
    if not 0 < low <= min(opening, close) <= max(opening, close) <= high or atr <= 0:
        fail("ANALYSIS_INPUT_PENDING", "等待有效参考柱和 ATR14")
    if mode == "limit":
        if opening == close:
            fail("EMPTY_BODY", "参考柱无实体，今日跳过")
        edge = max(opening, close) if d == 1 else min(opening, close)
        price = align(edge - d * fraction * abs(opening - close), tick, d < 0)
    else:
        edge = high if d == 1 else low
        price = align(edge + d * offset * atr, tick, d > 0)
    if price <= 0:
        fail("PROTECTION_DISTANCE", "加仓价格不合法")
    stop = None if defer_stop else D(fixed) if fixed else align((low if d == 1 else high) - d * D(".3") * atr, tick, d < 0)
    if stop is not None and (stop <= 0 or stop % tick or d * (price - stop) <= 0):
        fail("PROTECTION_DISTANCE", "加仓止损方向或精度不合法")
    return dict(
        price=fmt(price),
        **({"sl": fmt(stop)} if stop is not None else {}),
        atr=fmt(atr),
        start=bar["start"],
        end=bar["end"],
        shape=dict(
            body=fmt(abs(opening - close)),
            upper=fmt(high - max(opening, close)),
            lower=fmt(min(opening, close) - low),
            span=fmt(high - low),
            rising=close > opening,
        ),
    )


def boundary(d, price, last, gap, stop, deviation=D(0)):
    if gap and d * (price - last) - deviation < gap:
        return "SCALE_GAP"
    if stop and d * (stop - price) <= deviation:
        return "SCALE_LIMIT"
    return None


def capacity(d, last, gap, stop):
    return max(0, int((d * (stop - last) / gap).to_integral_value(rounding=ROUND_CEILING)) - 1)


def allocation(
    policy,
    rule,
    original,
    maximum,
    d,
    last,
    *,
    count=0,
    used=D(0),
    index=0,
    once_used=False,
    days=None,
    today=False,
):
    step = D(rule["lot_step"])
    ladder = [D(v) for v in policy.ladder]
    for lots in ladder:
        if quantity(lots, rule) != lots:
            fail("LOT_STEP", "档位手数必须符合合约步长")
    once = D(0)
    if policy.once and not once_used:
        once = align(original * D(policy.once.ratio), step, False)
        if once < D(rule["lot_min"]):
            once = D(0)
        elif once > D(rule["lot_max"]):
            fail("LOT_STEP", "比例量超出合约上限")
    tick = D(rule["tick_size"])
    gap = align(D(policy.spacing or 0), tick, True)
    stop = D(policy.stop_at or 0)
    if stop % tick or (policy.fixed_sl and D(policy.fixed_sl) % tick):
        fail("PRICE_STEP", "停止价或固定止损不符合价格步长")
    spaces = capacity(d, last, gap, stop) if gap else 1
    times = min(spaces, max(0, maximum - count))
    if days is not None and policy.daily:
        times = min(times, max(0, days) + int(today))
    available = max(D(0), D(policy.total_lots) - used)
    options = []
    for extra in [D(0), once] if once and times and once <= available else [D(0)]:
        total, n = extra, int(bool(extra))
        # A once-only reversal can use today's remaining slot, but a new
        # daily ladder cannot start until the next complete session.
        limit = times
        if days is not None and policy.daily and not policy.repeat and not extra:
            limit = min(limit, days)
        for lots in ladder[index:]:
            if n >= limit or total + lots > available:
                break
            total += lots
            n += 1
        options.append(dict(includes_once=bool(extra), count=n, lots=fmt(total)))
    return dict(
        once=fmt(once),
        next_lots=fmt(ladder[index]) if index < len(ladder) else None,
        gap=fmt(gap),
        spaces=spaces,
        paths=options,
        available_lots=fmt(available),
        available_count=max(0, maximum - count),
        reachable=fmt(max(D(x["lots"]) for x in options)),
    )


def risk(orders, d, value):
    return sum(
        (D(x["lots"]) * value * max(D(0), d * (D(x["open_price"]) - D(x["sl"]))) for x in orders),
        D(0),
    )


def scenario(orders, d, value, mark, distance):
    """Mark at executable liquidation side. Closed tickets stay at SL on reversal."""

    def pnl(order, price):
        entry, stop, lots = (D(order[k]) for k in ("open_price", "sl", "lots"))
        return lots * value * max(d * (stop - entry), d * (price - entry)) + D(
            order.get("fees_usd", 0)
        )

    def net(price):
        return sum((pnl(o, price) for o in orders), D(0))

    start = net(mark)
    end = net(mark - d * distance)
    stopped = sum((pnl(o, D(o["sl"])) for o in orders), D(0))
    lots = sum((D(o["lots"]) for o in orders), D(0))
    avg = sum((D(o["lots"]) * D(o["open_price"]) for o in orders), D(0)) / lots if lots else D(0)
    return dict(
        lots=fmt(lots),
        average=fmt(avg),
        floating=fmt(start),
        after=fmt(end),
        giveback=fmt(start - end),
        stopped=fmt(stopped),
        risk=fmt(risk(orders, d, value)),
    )


def simulate(orders, d, value, bid, ask, distance, candidates, budget):
    """Walk legs in supplied path order. Commission/swap are already converted to USD."""
    if not 0 < bid <= ask or value <= 0 or distance <= 0:
        fail("QUOTE_STALE", "需要有效的报价和试算距离")
    mark = bid if d == 1 else ask
    spread = ask - bid
    held = list(orders)
    result = dict(current=scenario(held, d, value, mark, distance), rows=[], distance=fmt(distance))
    for item in candidates:
        entry, stop = D(item["price"]), D(item["sl"])
        mark = entry - d * spread
        if d * (mark - stop) <= 0:
            result["reason"] = "PROTECTION_DISTANCE"
            break
        if any(d * (mark - D(o["sl"])) <= 0 for o in held):
            result["reason"] = "PRIOR_STOP"
            break
        before = scenario(held, d, value, mark, distance)
        held.append(dict(open_price=entry, sl=stop, lots=item["lots"]))
        after = scenario(held, d, value, mark, distance)
        remaining = budget - D(after["risk"])
        result["rows"].append(dict(**item, before=before, after=after, remaining=fmt(remaining)))
        if remaining < 0:
            result["reason"] = "GROUP_RISK_LIMIT"
            break
    return result
