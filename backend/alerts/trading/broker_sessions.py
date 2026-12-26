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
        # Same-second OnTick events have different ring cursors. A new snapshot alone
        # cannot confirm identical timestamps, especially after reconnect.
        tape = snap.get("opening_tapes", {}).get(symbol) or {}
        prior = acct.snapshot.get("opening_tapes", {}).get(symbol) or {}
        ticks = tape.get("ticks", [])
        sequenced = bool(
            prior
            and len(ticks) >= 2
            and tape.get("epoch") == prior.get("epoch")
            and tape["sequence"] > prior["sequence"]
            and (tape.get("tradable") or [])[-2:] == [True, True]
            and ticks[-2][0] == ticks[-1][0] == stamp
            and valid
            and Decimal(ticks[-1][1]) == Decimal(price["bid"])
            and Decimal(ticks[-1][2]) == Decimal(price["ask"])
        )
        # A single bridge snapshot can contain two new, independent OnTick events.
        batch = bool(
            valid
            and prior
            and len(ticks) >= 2
            and tape["epoch"] == prior["epoch"]
            and tape["since"] == prior["since"]
            and acct.sequence
            and 2 <= tape["sequence"] - prior["sequence"] <= len(ticks)
            and (tape.get("tradable") or [])[-2:] == [True, True]
            and 0 <= at - ticks[-2][0] <= FRESH_MS
            and ticks[-2][0] <= ticks[-1][0] == stamp
            and 0 < Decimal(ticks[-2][1]) <= Decimal(ticks[-2][2])
            and Decimal(ticks[-1][1]) == Decimal(price["bid"])
            and Decimal(ticks[-1][2]) == Decimal(price["ask"])
        )
        if batch:
            earlier = schedule(acct.identity, data, symbol, ticks[-2][0], project=True)
            batch = (
                earlier["trade"]
                and earlier["quote"]
                and earlier["next_boundary"] == state["next_boundary"]
                and not any(
                    sym == symbol and start <= at and end > ticks[-2][0]
                    for sym, start, end in closures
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
        elif batch or (
            prev.get("phase") in ("open", "confirming")
            and prev.get("revision") == version
            and prev.get("next_boundary") == state["next_boundary"]
            and acct.sequence
            and 0 <= at - acct.snapshot["captured_at"] <= FRESH_MS
            and stamp >= prev["stamp"]
            and stamp - prev["stamp"] <= FRESH_MS
            and (prev["phase"] == "open" or stamp > prev["stamp"] or sequenced)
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


def exceptions(db, symbol):
    from .session_exceptions import KEY

    row = db.get(Preference, KEY) if db is not None else None
    return [
        (a, b)
        for name, a, b in (row.value["windows"] if row and row.value.get("windows") else [])
        if name == symbol
    ]


def native_window(acct, symbol, at, db=None):
    """Union weekly closures and confirmed exceptions, including contiguous holidays."""
    state = status(acct, symbol, at)
    if not state or state["phase"] != "closed" or not dukascopy(acct.identity):
        return None
    data = acct.snapshot["broker_sessions"]
    rows = data["symbols"].get(symbol)
    if not rows:
        return None
    wall = instant(at).astimezone(NY).replace(tzinfo=None) + timedelta(hours=7)
    sunday = wall.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
        days=(wall.weekday() + 1) % 7
    )
    periods = exceptions(db, symbol)
    edges = {t for pair in periods for t in pair}
    for times in rows.values():
        for edge in {v % 604800 for pair in times for v in pair}:
            if active(times, (edge - 1) % 604800) == active(times, edge):
                continue
            for week in range(-2, 4):
                t = sunday + timedelta(weeks=week, seconds=edge, hours=-7)
                dt = t.replace(tzinfo=NY)
                if dt.utcoffset() != dt.replace(fold=1).utcoffset():
                    return None
                edges.add(int(dt.timestamp() * 1000))

    def opened(t):
        active_now = schedule(acct.identity, data, symbol, t, project=True)
        return (
            active_now["trade"] and active_now["quote"] and not any(a <= t < b for a, b in periods)
        )

    if opened(at):
        return None
    transitions = [(t, opened(t)) for t in sorted(edges) if opened(t - 1) != opened(t)]
    close = max((t for t, o in transitions if t <= at and not o), default=None)
    start = min((t for t, o in transitions if t > at and o), default=None)
    if close and not start:
        return close, None, None
    if close and start:
        return close, start, min((t for t, o in transitions if t > start and not o), default=None)


def carry_halts(acct, snap):
    """A 132 veto belongs to one account/symbol, never to the protection path."""
    halted = {}
    for symbol, old in acct.snapshot.get("broker_halts", {}).items():
        state = snap.get("broker_sessions", {}).get("states", {}).get(symbol, {})
        allowed = next(
            (i["trade_allowed"] for i in snap["instruments"] if i["symbol"] == symbol), None
        )
        current = dict(old)
        if snap["captured_at"] > old["at"] and snap["broker_online"] and snap["ea_online"]:
            if state.get("phase") == "closed" or allowed is False:
                current["closed"] = True
            elif (
                current.get("closed")
                and state.get("phase") == "open"
                and allowed
                and state.get("stamp", 0) > old["at"]
            ):
                continue
        halted[symbol] = current
    if halted:
        snap["broker_halts"] = halted


def retain_quotes(acct, snap, generation):
    """Keep the newest verified pair, including the final tick in a close-boundary snapshot."""
    retained = dict(acct.snapshot.get("last_verified_quotes", {}))
    data = snap.get("broker_sessions", {})
    if snap["broker_online"] and snap["ea_online"]:
        for symbol, quote in snap["quotes"].items():
            stamp = quote["observed_at"]
            previous = retained.get(symbol, {})
            if (
                not stamp
                or stamp < previous.get("observed_at", 0)
                or not 0 <= snap["captured_at"] - stamp <= FRESH_MS
            ):
                continue
            tape = snap["opening_tapes"].get(symbol, {})
            if stamp == previous.get("observed_at") and not (
                tape.get("epoch")
                and tape["epoch"] == previous.get("epoch")
                and tape["sequence"] > (previous.get("cursor") or 0)
            ):
                continue
            state = data.get("states", {}).get(symbol)
            if state and state["phase"] != "open":
                old = acct.snapshot.get("broker_sessions", {}).get("states", {}).get(symbol, {})
                boundary = old.get("next_boundary")
                if not (
                    state["phase"] == "closed"
                    and old.get("phase") == "open"
                    and boundary
                    and stamp < boundary <= snap["captured_at"]
                    and old.get("revision") == state["revision"]
                ):
                    continue
            if tape.get("tradable") is not None:
                if not tape["tradable"] or not tape["tradable"][-1]:
                    continue
                tick, bid, ask = tape["ticks"][-1]
                if (
                    tick != stamp
                    or Decimal(bid) != Decimal(quote["bid"])
                    or Decimal(ask) != Decimal(quote["ask"])
                ):
                    continue
            retained[symbol] = dict(
                quote,
                generation=generation,
                sequence=snap["sequence"],
                epoch=tape.get("epoch"),
                cursor=tape.get("sequence"),
            )
    if retained:
        snap["last_verified_quotes"] = retained
