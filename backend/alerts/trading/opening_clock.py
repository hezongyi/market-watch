"""Bind a single recovery to the uninterrupted MT4 observation started at activation."""

from decimal import Decimal

from ..storage import Preference
from .broker_sessions import exceptions, native_window, schedule, status
from .domain import FRESH_MS, fail


def anchor(acct, policy, at):
    snap = acct.snapshot
    symbol = policy["symbol"]
    tape = snap.get("opening_tapes", {}).get(symbol)
    session = status(acct, symbol, at)
    if (
        not tape
        or tape.get("tradable") is None
        or not session
        or session["phase"] != "closed"
        or not snap.get("broker_online")
        or not snap.get("ea_online")
        or tape["since"] > at
        or tape["sequence"] < len(tape["ticks"])
        or any(
            t >= policy["closed_at"] and tradable
            for (t, _, _), tradable in zip(tape["ticks"], tape["tradable"], strict=True)
        )
    ):
        fail("OPENING_POLICY", "无法确认休市观察起点，请重新核对")
    return dict(
        epoch=tape["epoch"],
        cursor=tape["sequence"],
        since=tape["since"],
        closure_id=policy["closure_id"],
        expected=policy["expected"],
        deadline=policy["deadline"],
    )


def resolve(db, acct, p, old, activated, at):
    """Return durable clock facts. No timer, permission change or snapshot can start it."""
    snap = acct.snapshot
    symbol = p["symbol"]
    session = status(acct, symbol, at)
    tape = snap.get("opening_tapes", {}).get(symbol)
    state = dict(old)

    def review():
        return dict(state, terminal="review", reason="OPENING_INCOMPLETE")

    if not activated or state.get("closure_id") != p["closure_id"]:
        return review()
    if not tape or not session or not snap.get("broker_online") or not snap.get("ea_online"):
        return state if at < p["deadline"] and at < state.get("window", p["deadline"]) else review()
    base = tape["sequence"] - len(tape["ticks"])
    if (
        tape["epoch"] != state["epoch"]
        or tape["since"] != state["since"]
        or not 0 <= base <= state["cursor"] <= tape["sequence"]
    ):
        return review()
    flags = tape.get("tradable")
    if flags is None or len(flags) != len(tape["ticks"]):
        return review()
    if "start" not in state and not state.get("candidate"):
        # Pre-open indicative prices are logged but cannot establish a trading opportunity.
        for flag in flags[state["cursor"] - base :]:
            if flag:
                break
            state["cursor"] += 1
            state["indicative"] = state.get("indicative", 0) + 1
    if not all(flags[state["cursor"] - base :]):
        return review()
    captured = snap["captured_at"]
    if not 0 <= at - captured <= FRESH_MS or not 0 <= at - session["observed_at"] <= 7200000:
        return state if at < state.get("window", p["deadline"]) else review()
    periods = exceptions(db, symbol)
    if (
        not state.get("candidate")
        and session["phase"] == "closed"
        and (
            state.get("forecast_revision") != session.get("revision")
            or at >= state.get("forecast_check", 0)
        )
    ):
        forecast = native_window(acct, symbol, at, db)
        if forecast and forecast[0] == p["closed_at"]:
            state.update(
                expected=forecast[1],
                forecast_revision=session.get("revision"),
                forecast_check=at + 60000,
            )
    if "start" in state:
        first = state["start"]
        if session["phase"] == "closed" and at < state["window"]:
            return review()
    else:
        ticks = tape["ticks"][state["cursor"] - base :]
        if not ticks:
            if state.get("candidate"):
                return review()
            if at >= p["deadline"]:
                return dict(state, terminal="skip", reason="OPENING_TIMEOUT")
            return state
        first, bid, ask = ticks[0]
        if not activated < first <= captured or not 0 < Decimal(bid) <= Decimal(ask):
            return review()
        # A candidate may survive a worker restart, but cannot be replaced by a later quote.
        candidate = [first, bid, ask]
        if state.setdefault("candidate", candidate) != candidate:
            return review()
    market = schedule(acct.identity, snap["broker_sessions"], symbol, first, project=True)
    if (
        not market
        or not market["trade"]
        or not market["quote"]
        or any(a <= first < b for a, b in periods)
    ):
        # A corrected broker schedule may later substantiate an early open.
        return (
            state if at < min(first + 300000, p["deadline"]) and "start" not in state else review()
        )
    limits = [market["next_boundary"]] if market["next_boundary"] else []
    limits.extend(a for a, _ in periods if a > first)
    end = min(limits, default=None)
    until = min(end or p["deadline"], p["deadline"], state.get("until", p["deadline"]))
    if p["retest"] and not end:
        return review()
    if "start" not in state:
        if len(ticks) < 2 or session["phase"] != "open" or not snap.get("opening_agent_v2"):
            return state if at < min(first + 300000, until) else review()
        second, bid, ask = ticks[1]
        if (
            not first <= second <= captured
            or second >= until
            or not 0 < Decimal(bid) <= Decimal(ask)
        ):
            return review()
        # Account lock serializes first publication. Never borrow another plan's
        # continuity: each reader must independently prove exactly the same path.
        key = "oms.recovery." + p["closure_id"]
        facts = dict(
            epoch=tape["epoch"],
            since=tape["since"],
            first=candidate,
            second=[second, bid, ask],
            cursor=state["cursor"] + 2,
        )
        shared = db.get(Preference, key)
        if shared is None:
            shared = Preference(key=key, value=facts)
            db.add(shared)
            db.flush()
        elif shared.value != facts:
            return review()
        state.update(start=first, confirmed_at=second)
    if until <= first:
        return review()
    state.update(window=min(first + 300000, until), until=until)
    return state
