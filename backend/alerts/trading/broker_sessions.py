"""Account-local MT4 sessions. Weekly times can veto entry, never authorize a gap trade."""

import re
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from ..storage import Preference, instant
from .domain import FRESH_MS, digest

SYMBOLS = ("EURUSD", "USDCAD", "XAUUSD", "BTCUSD")
NY = ZoneInfo("America/New_York")
HOUR = 3600000


def dukascopy(identity):
    env = identity.get("environment")
    return (
        env in ("demo", "live")
        and identity.get("broker", "").lower() == "dukascopy bank sa"
        and bool(re.fullmatch(f"dukascopy-{env}-[0-9]+", identity.get("server", ""), re.I))
    )


def normalize(raw, at):
    if (
        not isinstance(raw, dict)
        or type(raw.get("observed_at")) is not int
        or not 0 <= at - raw["observed_at"] <= 2 * HOUR
    ):
        return None
    symbols = {}
    for symbol in SYMBOLS:
        try:
            source = raw["symbols"][symbol]
            intervals = {}
            for kind in ("trade", "quote"):
                rows = source[kind]["rows"]
                if not isinstance(rows, list) or not 1 <= len(rows) <= 112:
                    raise ValueError
                periods = []
                for row in rows:
                    if (
                        not isinstance(row, list)
                        or len(row) != 3
                        or not all(type(v) is int for v in row)
                    ):
                        raise ValueError
                    day, start, end = row
                    if not (
                        0 <= day < 7 and 0 <= start < 86400 and 0 <= end <= 86400 and start != end
                    ):
                        raise ValueError
                    left = day * 86400 + start
                    right = day * 86400 + end + (86400 if end < start else 0)
                    if periods and left < periods[-1][1]:
                        raise ValueError
                    periods.append([left, right])
                if periods[-1][1] > 604800 + periods[0][0]:
                    raise ValueError
                intervals[kind] = periods
            symbols[symbol] = intervals
        except (KeyError, TypeError, ValueError):
            continue
    return dict(observed_at=raw["observed_at"], symbols=symbols) if symbols else None


def active(periods, second):
    return any(a <= second < b or a <= second + 604800 < b for a, b in periods)


def schedule(identity, session, symbol, at, *, project=False):
    if (
        not session
        or not dukascopy(identity)
        or (not project and not 0 <= at - session["observed_at"] <= 2 * HOUR)
    ):
        return None
    rows = session["symbols"].get(symbol)
    if not rows:
        return None
    # Dukascopy server midnight corresponds to 17:00 New York, including US DST.
    local = instant(at).astimezone(NY).replace(tzinfo=None) + timedelta(hours=7)
    second = (
        ((local.weekday() + 1) % 7) * 86400 + local.hour * 3600 + local.minute * 60 + local.second
    )
    bounds = []
    for kind in ("trade", "quote"):
        for a, b in rows[kind]:
            for edge in (a, b):
                if active(rows[kind], (edge - 1) % 604800) == active(rows[kind], edge % 604800):
                    continue
                offset = (edge - second) % 604800 or 604800
                wall = local.replace(microsecond=0) + timedelta(seconds=offset, hours=-7)
                native = wall.replace(tzinfo=NY)
                if native.utcoffset() == native.replace(fold=1).utcoffset():
                    stamp = int(native.timestamp() * 1000)
                    if stamp > at:
                        bounds.append(stamp)
    return dict(
        trade=active(rows["trade"], second),
        quote=active(rows["quote"], second),
        next_boundary=min(bounds, default=None),
    )


def sync(db, acct, snap, raw):
    at = snap["captured_at"]
    data = normalize(raw, at)
    previous = acct.snapshot.get("broker_sessions") or {}
    if not dukascopy(acct.identity):
        return
    if not data:
        if previous:
            snap["broker_sessions"] = {
                **previous,
                "states": {s: dict(v, phase="waiting") for s, v in previous["states"].items()},
            }

        return
    from .session_exceptions import KEY

    breaks = db.get(Preference, KEY)
    closures = breaks.value.get("windows", []) if breaks else []
    revision = digest([acct.id, acct.identity, data["symbols"]])
    if previous.get("revision") != revision:
        db.merge(Preference(key="oms.sessions." + revision, value=dict(account_id=acct.id, **data)))
    data.update(revision=revision, states={})
    snap["broker_sessions"] = data
    for symbol, old in previous.get("states", {}).items():
        if symbol not in data["symbols"]:
            data["states"][symbol] = dict(old, phase="waiting")
    for symbol in data["symbols"]:
        version = digest([acct.id, acct.identity, symbol, data["symbols"][symbol]])
        state = schedule(acct.identity, data, symbol, at)
        prev = previous.get("states", {}).get(symbol, {})
        price = snap["quotes"].get(symbol) or {}
        stamp = price.get("observed_at") or 0
        allowed = any(i["symbol"] == symbol and i["trade_allowed"] for i in snap["instruments"])
        valid = (
            snap["broker_online"]
            and snap["ea_online"]
            and allowed
            and 0 <= at - stamp <= FRESH_MS
            and 0 < Decimal(price["bid"]) <= Decimal(price["ask"])
        )
        if valid:
            observed = schedule(acct.identity, data, symbol, stamp, project=True)
            valid = (
                observed["trade"]
                and observed["quote"]
                and observed["next_boundary"] == state["next_boundary"]
                and not any(
                    sym == symbol and start <= at and end > stamp for sym, start, end in closures
                )
            )
        if (
            not state["trade"]
            or not state["quote"]
            or any(sym == symbol and start <= at < end for sym, start, end in closures)
        ):
            phase = "closed"
        elif not valid:
            phase = "waiting"
        elif (
            prev.get("phase") in ("open", "confirming")
            and prev.get("revision") == version
            and prev.get("next_boundary") == state["next_boundary"]
            and acct.sequence
            and 0 <= at - acct.snapshot["captured_at"] <= FRESH_MS
            and stamp >= prev["stamp"]
            and stamp - prev["stamp"] <= FRESH_MS
            and (prev["phase"] == "open" or stamp > prev["stamp"])
        ):
            phase = "open"
        else:
            phase = "confirming"
        data["states"][symbol] = dict(**state, phase=phase, stamp=stamp, revision=version)


def status(acct, symbol, at):
    data = acct.snapshot.get("broker_sessions")
    if not data or symbol not in data["states"]:
        return None
    state = data["states"][symbol]
    if (
        not 0 <= at - data["observed_at"] <= 2 * HOUR
        or not 0 <= at - acct.snapshot["captured_at"] <= FRESH_MS
        or (state["next_boundary"] and at >= state["next_boundary"])
    ):
        return {**state, "phase": "waiting", "observed_at": data["observed_at"]}
    return {**state, "observed_at": data["observed_at"]}


def conflicts(db, acct, symbol, start, end, at, expected=None):
    """Do not reinterpret a frozen opening window when a closure is announced."""
    if not dukascopy(acct.identity):
        return False
    from .session_exceptions import KEY

    breaks = db.get(Preference, KEY)
    if breaks and any(
        sym == symbol and a < end and b > start for sym, a, b in breaks.value.get("windows", [])
    ):
        return True
    state = status(acct, symbol, at)
    if expected and (not state or state["revision"] != expected):
        return True
    if not state:
        return False
    data = acct.snapshot["broker_sessions"]
    if not 0 <= at - data["observed_at"] <= 2 * HOUR:
        return True
    projected = schedule(acct.identity, data, symbol, start, project=True)
    return (
        not projected
        or not projected["trade"]
        or not projected["quote"]
        or bool(projected["next_boundary"] and projected["next_boundary"] < end)
    )
