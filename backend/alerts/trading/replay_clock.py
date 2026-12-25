"""Read-only chart chronology. Never use these timestamps for execution."""
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DUKA = "Dukascopy MT4 (New York +7h)"


def replay_zone(identity, manual=None):
    name = identity.get("archive_timezone")
    if not name:
        # Dukascopy documents MT4 midnight as New York 17:00, including US DST.
        # https://www.dukascopy.com/swiss/english/forex/mt4-accounts/
        env = identity.get("environment")
        if (env in ("demo", "live") and (identity.get("broker") or "").lower() == "dukascopy bank sa"
                and re.fullmatch(f"dukascopy-{env}-[0-9]+", identity.get("server") or "", re.I)):
            return DUKA
    for candidate in (name, manual):
        if candidate:
            try:
                return ZoneInfo(candidate).key
            except (ValueError, TypeError, ZoneInfoNotFoundError):
                continue
    return None


def replay_ms(stamp, zone):
    if not stamp or not zone:
        return None
    try:
        native = datetime.fromisoformat(stamp)
        if native.tzinfo is not None:
            return int(native.timestamp() * 1000)
        if zone == DUKA:
            native -= timedelta(hours=7)
            zone = "America/New_York"
        dt = native.replace(tzinfo=ZoneInfo(zone))
        # Both nonexistent spring times and repeated autumn times are unsafe.
        if dt.utcoffset() != dt.replace(fold=1).utcoffset():
            return None
        return int(dt.timestamp() * 1000)
    except (ValueError, TypeError, OverflowError, ZoneInfoNotFoundError):
        return None


def observed_clock(snapshot, facts):
    """Only attest a timestamp observed near the fill, never backdate a current offset."""
    from .order_target import broker_offset

    if not snapshot.get("captured_at") or not snapshot.get("broker_clock"):
        return {}
    offset = broker_offset(snapshot)
    if offset is None:
        return {}
    result = {}
    for field in ("opened", "ended"):
        native = replay_ms(facts.get(field), "UTC")
        if native is None:
            continue
        utc = native - offset * 1000
        if 0 <= snapshot["captured_at"] - utc <= 15000:
            result[field] = {"native": facts[field], "utc_ms": utc, "offset_seconds": offset}
    return result


def event_ms(facts, field, zone):
    recorded = (facts.get("replay_clock") or {}).get(field)
    if recorded and recorded["native"] == facts.get(field):
        return recorded["utc_ms"]
    return replay_ms(facts.get(field), zone)
