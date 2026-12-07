"""Sampled crossing rules. A moved ATR threshold is never itself a crossing."""

from decimal import Decimal


def crossing(previous, current, kind):
    if not previous or current["observed_at"] <= previous["observed_at"]:
        return False
    if current["observed_at"] - previous["observed_at"] > 15_000:
        return False
    if (previous["threshold_version"] != current["threshold_version"] or
            previous.get("epoch") != current.get("epoch") or previous.get("mode") != current.get("mode")):
        return False
    a, b, threshold = Decimal(previous["price"]), Decimal(current["price"]), Decimal(current["threshold"])
    return a <= threshold < b if kind == "cross_above" else a >= threshold > b


def atr_threshold(boundary, atr_closed, direction):
    """Explicit 0.3 version: caller supplies the last ended H4 ATR, frozen for its next H4."""
    return str(Decimal(boundary) + (1 if direction == "above" else -1) * Decimal("0.3") * Decimal(atr_closed))


def freeze_observed_root(sample, submitted_at):
    """Simulation rule candidate, never a final-bar high/low or a future observation."""
    if sample["observed_at"] > submitted_at or sample["h4_start"] > sample["observed_at"]:
        raise ValueError("Root evidence cannot come from the future")
    return {key: sample[key] for key in ("source_id", "revision", "h4_start", "observed_at", "low", "high")}
