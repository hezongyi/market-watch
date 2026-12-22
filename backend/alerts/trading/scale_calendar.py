"""Scale strategy windows intersect the approved market calendar and source schedule."""

from ..domain import Calendar, scheduled_open
from ..storage import instant
from .btc_feed import PREFIX
from .entry_signal import periods as source_periods


def periods(db, binding, start, end):
    # NY17 excludes full FX weekend periods. Never use that convention to
    # certify missing minutes inside an otherwise tradable source candle.
    fx = binding.calendar == Calendar.NY17 and not binding.composite_id.startswith(PREFIX)
    for left, right in source_periods(db, binding, start, end):
        if fx and not scheduled_open(instant(left), Calendar.NY17):
            continue
        yield left, right


def daily_windows(db, binding, at, deadline, limit):
    """Only future opens before the deadline, bounded by the approved count."""
    from itertools import islice

    from .candle_capture import capture_period

    if deadline <= at:
        return []
    end = capture_period(deadline - 1, "D1", binding.calendar)[1]
    starts = (left for left, _ in periods(db, binding, at, end) if at <= left < deadline)
    return list(islice(starts, limit))
