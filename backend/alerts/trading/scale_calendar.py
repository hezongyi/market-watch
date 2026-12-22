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
