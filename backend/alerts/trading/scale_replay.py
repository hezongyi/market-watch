"""Read-only daily scenarios using confirmed self-built bars, never broker commands."""

from decimal import Decimal as D

from ..capabilities.context import CapabilityError
from .inputs import candle_capture_bar
from .scale_calendar import periods
from .scale_math import boundary, fmt, levels
from .scale_review import source


def confirmed_minutes(db, binding, sample, at):
    """Use only the same revision and minute coverage that produced this D1 bar."""
    from ..composite_series import read_window
    from . import btc_feed

    day = sample["bar"]
    left, right = day["start"], day["end"]
    if binding.composite_id.startswith(btc_feed.PREFIX):
        try:
            bars = btc_feed.bars(db, binding.model_copy(update={"timeframe": "M1"}), right, limit=1500)
        except CapabilityError as error:
            if error.code != "ANALYSIS_INPUT_PENDING":
                raise
            return []
        minutes = [b for b in bars if b["start"] >= left]
    else:
        if sample.get("input_revision") is None:
            return []
        page = read_window(db, binding.composite_id, "M1", left, right,
                           revision_id=binding.revision_id, input_revision=sample["input_revision"], now=at)
        minutes = page["bars"]
    if not minutes or len(minutes) != day.get("observed_minutes"):
        return []
    previous = left
    for b in minutes:
        if (not b.get("source_confirmed") or not b.get("complete") or b.get("session_conflict")
                or not previous <= b["start"] < b["end"] <= right or b["end"] - b["start"] != 60000):
            return []
        previous = b["end"]
    if (max(D(b["high"]) for b in minutes) != D(day["high"])
            or min(D(b["low"]) for b in minutes) != D(day["low"])):
        return []
    return minutes


def sell_sequence(minutes, breakout, price, sl):
    """A later Bid >= SL implies Ask >= SL. A lower Bid alone cannot exclude an Ask hit."""
    for i, bar in enumerate(minutes):
        touched = D(bar["low"]) <= price if breakout else D(bar["high"]) >= price
        if touched:
            if D(bar["high"]) >= sl:
                return None
            for later in minutes[i + 1:]:
                if D(later["high"]) >= sl:
                    return dict(entry_minute=bar["start"], sl_confirmed_by=later["start"])
            return None
    return None


def walk(policy, d, tick, last, gap, remaining, amounts, days, *, minutes=None):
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
        elif d > 0 and (hit or policy.daily == "breakout"):
            # Bid below a buy stop does not establish that Ask stayed below it.
            row.update(reason="ORDER_UNKNOWN", possible_lots=["0", amounts[index]])
            break
        elif hit:
            if sl and not stop and minutes is not None:
                sequence = sell_sequence(minutes(current), policy.daily == "breakout", price, D(target["sl"]))
                if sequence:
                    row.update(reason="ASSUMED_FILL_SL", **sequence)
                    remaining -= D(amounts[index])
                    last = price
                    index += 1
                    continue
            if sl or stop:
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
    if step.condition.scale.initial_stop_v1:
        from .domain import fail
        fail("REPLAY_DYNAMIC_STOP", "日线回放无法还原盘中独立止损，使用风险试算")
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
        minutes=lambda sample: confirmed_minutes(db, binding, sample, at),
    )
    result = dict(assumed=True, revision_id=binding.revision_id, calendar=binding.calendar, rows=rows)
    if missing is not None or len(dates) < count + 1:
        result.update(reason="ANALYSIS_INPUT_PENDING", missing_at=missing)
    return result
