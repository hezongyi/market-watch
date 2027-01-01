"""Public holiday closures are a veto only. Never infer open from a missing event."""

import logging
from email.utils import parsedate_to_datetime

import httpx

from ..config import settings
from ..storage import Preference, now_ms, transaction
from .broker_sessions import SYMBOLS, dukascopy
from .domain import digest

URL = "https://freeserv.dukascopy.com/2.0/api/"
KEY = "oms.sessions.dukascopy.breaks.v1"
DAY = 86400000


def parse(rows, at):
    if not isinstance(rows, list) or not rows or len(rows) > 10000:
        raise ValueError("unverified events")
    windows = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid event")
        name = (
            str(row.get("instrument_title") or row.get("instrument") or "").upper().replace("/", "")
        )
        if name not in SYMBOLS:
            continue
        start, end = int(row["start"]), int(row["end"])
        if not (10**12 < start < end < 10**13 and end - start <= 7 * DAY):
            raise ValueError("invalid epoch")
        if start < at + 30 * DAY and end > at:
            windows.append([name, start, end])
    if not windows:
        raise ValueError("no exact contracts")
    return sorted(windows)


def retry_time(at, error, code, failures):
    # Keep the provider cooldown even across restarts. Never shorten Retry-After.
    delay = DAY if code in (403, 429) else min(DAY, (DAY // 4) * 2 ** min(2, failures))
    until = at + delay
    if isinstance(error, httpx.HTTPStatusError):
        raw = error.response.headers.get("Retry-After", "").strip()
        if raw:
            try:
                target = at + int(raw) * 1000 if raw.isdecimal() else int(
                    parsedate_to_datetime(raw).timestamp() * 1000
                )
                if target <= 253402300799999:
                    return max(until, target)
            except (ValueError, TypeError, OverflowError, OSError):
                pass
    return until


def market_health(db, acct, at):
    """Display only. A weekly session or missing holiday data cannot confirm open."""
    from .broker_sessions import status

    supported = dukascopy(acct.identity)
    row = db.get(Preference, KEY) if supported else None
    data = row.value if row else {}
    calendar = "unavailable"
    if data.get("error") == 429:
        calendar = "limited"
    elif not data.get("error") and 0 <= at - data.get("checked_at", 0) <= DAY + 3600000:
        calendar = "current"
    states = {}
    for symbol in SYMBOLS:
        state = status(acct, symbol, at) or {}
        end = max((b for s, a, b in data.get("windows", []) if s == symbol and a <= at < b), default=None)
        halted = symbol in acct.snapshot.get("broker_halts", {})
        phase = "closed" if end or halted else state.get("phase", "waiting")
        # An expected quote stream is a diagnostic only, never permission to trade.
        if (phase == "waiting" and calendar == "current" and state.get("trade")
                and state.get("quote") and 0 <= at - state["observed_at"] <= 7200000
                and (not state.get("next_boundary") or at < state["next_boundary"])):
            phase = "expected"
        boundary = end or state.get("next_boundary")
        if not end and state:
            boundary = min(boundary or at + DAY, state["observed_at"] + 7200000)
        states[symbol] = dict(phase=phase, until=boundary)
    return dict(calendar=calendar if supported else "unsupported", retry_at=data.get("retry_at") if data.get("error") else None, states=states)


def refresh():
    at = now_ms()
    with transaction() as db:
        previous = db.get(Preference, KEY)
        old = previous.value if previous else {}
        if old.get("retry_at", 0) > at:
            return
    # No DB connection or trading lock held while waiting on the public feed.
    try:
        with httpx.Client(
            timeout=10, proxy=settings.market_proxy or None, trust_env=False
        ) as client:
            response = client.get(
                URL,
                params=dict(
                    group="trading",
                    method="breaks",
                    enabled="true",
                    start=at - 7 * DAY,
                    end=at + 30 * DAY,
                ),
            )
            response.raise_for_status()
            windows = parse(response.json(), at)
        windows = sorted(
            [
                list(item)
                for item in {tuple(w) for w in windows + old.get("windows", []) if w[2] > at}
            ]
        )
        value = dict(windows=windows, version=digest(windows), checked_at=at, retry_at=at + DAY)
    except (httpx.HTTPError, KeyError, TypeError, ValueError, OverflowError) as error:
        code = (
            error.response.status_code
            if isinstance(error, httpx.HTTPStatusError)
            else type(error).__name__
        )
        value = {
            **old,
            "error": code,
            "attempt_at": at,
            "failures": old.get("failures", 0) + 1,
            "retry_at": retry_time(at, error, code, old.get("failures", 0)),
        }
        logging.getLogger(__name__).warning("broker_calendar_unavailable type=%s", code)
    with transaction() as db:
        if "error" not in value:
            db.merge(Preference(key=KEY + "." + value["version"], value=value))
        db.merge(Preference(key=KEY, value=value))


def run(stop):
    while not stop.is_set():
        try:
            refresh()
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "broker_calendar_refresh_failed type=%s", type(exc).__name__
            )
        stop.wait(3600)


def closure(db, acct, symbol, at):
    if not dukascopy(acct.identity):
        return None
    data = db.get(Preference, KEY)
    if data:
        return max(
            (b for s, a, b in data.value.get("windows", []) if s == symbol and a <= at < b),
            default=None,
        )
