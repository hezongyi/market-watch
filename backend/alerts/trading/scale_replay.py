"""Read-only daily scenarios using confirmed self-built bars, never broker commands."""

from decimal import Decimal as D

from ..capabilities.context import CapabilityError
from .inputs import candle_capture_bar
from .scale_calendar import periods
from .scale_math import boundary, fmt, levels
from .scale_review import source


def walk(policy, d, tick, last, gap, remaining, amounts, days):
    """Bid OHLC cannot prove an Ask crossing or the sequence of intrabar events."""
    rows = []
    index = 0
    for prev, current in zip(days, days[1:]):
        bar = current["bar"]
        row = {"day": bar["start"], "index": index + 1, "last": fmt(last)}
        rows.append(row)
        if index >= len(amounts) or D(amounts[index]) > remaining:
            row["reason"] = "ADD_LIMIT"
            break
        try:
            target = levels(
                prev["bar"],
                prev["atr"],
                d,
                policy.daily,
                tick,
                D(policy.offset),
                D(policy.fraction),
                policy.fixed_sl,
            )
        except CapabilityError as err:
            row["reason"] = err.code
            continue
        price = D(target["price"])
        reason = boundary(d, price, last, gap, D(policy.stop_at))
        row.update(target=target, lots=amounts[index])
        high, low = D(str(bar["high"])), D(str(bar["low"]))
        stop = high >= D(policy.stop_at) if d > 0 else low <= D(policy.stop_at)
        hit = high >= price if (d > 0) == (policy.daily == "breakout") else low <= price
        sl = low <= D(target["sl"]) if d > 0 else high >= D(target["sl"])
        if reason:
            row["reason"] = reason
        elif hit:
            if d > 0 or sl or stop:
                row.update(reason="ORDER_UNKNOWN", possible_lots=["0", amounts[index]])
                break
            row.update(reason="ASSUMED_FILL")
            remaining -= D(amounts[index])
            last = price
            index += 1
        else:
            row.update(reason="NOT_TOUCHED")
        if stop:
            row["stopped"] = True
            break
    return rows


def replay(db, step, at, count, tick, last, gap, remaining, amounts):
    binding = source(step, "D1")
    dates = list(periods(db, binding, at - (count * 2 + 10) * 86400000, at))[-count - 1 :]
    samples = []
    missing = None
    for left, right in dates:
        try:
            sample = candle_capture_bar(db, binding, left, at=at)
        except CapabilityError as error:
            if error.code != "ANALYSIS_INPUT_PENDING":
                raise
            missing = left
            break
        bar = sample["bar"]
        if (
            bar["end"] != right
            or not bar.get("source_confirmed")
            or not bar.get("complete")
            or bar.get("session_conflict")
        ):
            missing = left
            break
        samples.append(sample)
    rows = walk(
        step.condition.scale,
        1 if step.intent.order_type == "buy" else -1,
        tick,
        last,
        gap,
        remaining,
        amounts,
        samples,
    )
    result = dict(assumed=True, revision_id=binding.revision_id, calendar=binding.calendar, rows=rows)
    if missing is not None or len(dates) < count + 1:
        result.update(reason="ANALYSIS_INPUT_PENDING", missing_at=missing)
    return result
