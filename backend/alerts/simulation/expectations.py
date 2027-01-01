"""Independent checks on the immutable input and broker trace. No OMS imports."""

from decimal import Decimal
from fractions import Fraction
from math import ceil, floor


def split_matches(orders, lots, requested, rule):
    step = Decimal(rule["lot_step"])
    minimum = Decimal(rule["lot_min"])
    sizes = [Decimal(o["lots"]) for o in orders]
    expected = min(requested, int(lots // (step * ceil(minimum / step))))
    return bool(
        sizes
        and len(sizes) == expected
        and sum(sizes) == lots
        and len({o["ticket"] for o in orders}) == expected
        and all(minimum <= v <= Decimal(rule["lot_max"]) and v % step == 0 for v in sizes)
        and max(sizes) - min(sizes) <= step
    )


def projection(signal, bars, tick):
    # Count observed candles, never wall time. Round once after exact extrapolation.
    if signal.get("multiplier"):
        raise ValueError("Missing independent ATR series")
    left, right = signal["points"]
    indices = {bar["start"]: i for i, bar in enumerate(bars)}
    i, j = indices[left["start"]], indices[right["start"]]
    if i >= j or any(b.get("source_confirmed") is not True for b in bars[i:]):
        raise ValueError("Incomplete trend window")
    a, b = Fraction(left["price"]), Fraction(right["price"])
    line = b + (b - a) * (len(bars) - j) / (j - i)
    units = line / Fraction(tick)
    target = (ceil(units) if signal["direction"] == "above" else floor(units)) * tick
    return dict(
        price=str(target),
        line=str(Decimal(line.numerator) / Decimal(line.denominator)),
        reference_end=bars[-1]["end"],
    )
