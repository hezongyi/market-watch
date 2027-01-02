"""Deterministic price geometry for review, execution and isolated replay."""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from .domain import fail


def price(value, rule, *, up):
    step = Decimal(rule["tick_size"])
    amount = Decimal(value)
    if amount % step == 0 and amount.as_tuple().exponent >= -10:
        return format(amount, "f")
    units = (amount / step).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return format(units * step, "f")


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
    if any(bar.get("source_confirmed") is not True for bar in bars[anchors[0].index :]):
        fail("ANALYSIS_INPUT_PENDING", "等待画线跨度内行情确认")
    line = Line(kind="trend_line", points=anchors, extend_right=True)
    return line_value(line, len(bars) if project_next else len(bars) - 1)


def check_trend_grid(points, tick):
    if (
        tick <= 0
        or len(points) != 2
        or points[0].start >= points[1].start
        or any(Decimal(p.price) <= 0 or Decimal(p.price) % tick for p in points)
    ):
        fail("DRAWING_BINDING_CHANGED", "请按合约最小变动价位选择两个先后有序的锚点")


def confirmed_observation(bar, at):
    if (
        bar.get("source_confirmed") is not True
        or bar.get("session_conflict")
        or bar.get("time_closed") is False
        or not bar["start"] < bar["end"] <= at
    ):
        return False
    return bar.get("complete") is True or (
        bar.get("complete") is False
        and bar.get("time_closed") is True
        and bar["end"] - bar["start"] > 60_000
        and (bar.get("observed_minutes") or 0) > 0
    )


def check_pending_side(payload, quote, at):
    from .domain import FRESH_MS

    kind = payload["order_type"]
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE", "等待券商报价")
    market = Decimal(quote["ask" if kind.startswith("buy") else "bid"])
    target = Decimal(payload["price"])
    if (kind in {"buy_limit", "sell_stop"} and market <= target) or (
        kind in {"buy_stop", "sell_limit"} and market >= target
    ):
        fail("ENTRY_LEVEL_PASSED", "报价已到达或越过挂单价，请重新审阅")


def rolling_price(level, raw, rule, direction, reference_end, revision_id, gaps):
    target = price(raw, rule, up=direction == "above")
    if Decimal(target) <= 0:
        fail("PRICE_STEP", "挂单目标必须为正")
    return dict(
        price=target,
        line=format(level, "f"),
        offset=format(raw - level, "f"),
        reference_end=reference_end,
        revision_id=revision_id,
        **({"history_gaps": gaps} if gaps is not None else {}),
    )
