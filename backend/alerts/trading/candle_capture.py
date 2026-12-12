"""Closed-candle price levels for a user-selected short capture plan."""

from decimal import Decimal


def capture_period(at, timeframe, calendar):
    from ..composite_series import period

    return period(at, timeframe, "utc0" if calendar == "utc" else calendar)


def levels(bar, atr):
    """Return frozen short entry and initial stop levels for one closed bar."""
    if bar.get("source_confirmed") is not True or bar.get("end") is None:
        raise ValueError("A confirmed, closed reference candle is required")
    high, low, atr = Decimal(str(bar["high"])), Decimal(str(bar["low"])), Decimal(str(atr))
    if not high.is_finite() or not low.is_finite() or not atr.is_finite() or high < low or atr <= 0:
        raise ValueError("Reference candle and ATR must be finite with positive ATR")
    buffer = atr * Decimal("0.3")
    return {"entry": str(low - buffer), "initial_sl": str(high + buffer)}


def tighter_short_stop(current_sl, proposed_sl):
    """A short protective stop may only move down; zero means missing protection."""
    current, proposed = Decimal(str(current_sl)), Decimal(str(proposed_sl))
    return proposed > 0 and (current <= 0 or proposed < current)


def protection_level(bar, atr):
    """Return the one-time protective stop from a confirmed breakout candle."""
    return levels(bar, atr)["initial_sl"]
