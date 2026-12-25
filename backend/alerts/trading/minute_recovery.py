"""Bounded, same-terminal M1 recovery. A response is never a quote or an order."""

from decimal import Decimal
from typing import Literal

from pydantic import Field
from sqlalchemy import select

from ..capabilities.models import Input
from ..storage import Preference, uid
from .domain import fail
from .schemas import Price

MINUTE = 60000
PAGE = 240 * MINUTE
SYMBOLS = ("EURUSD", "USDCAD", "XAUUSD")


class Response(Input):
    reason: Literal["unsynchronized"] | None = None
    request_id: str
    generation: int
    symbol: Literal["EURUSD", "USDCAD", "XAUUSD"]
    rows: list[tuple[int, Price, Price, Price, Price]] = Field(max_length=240)


def key(account, symbol):
    return f"oms.m1-recovery:{account}:{symbol}"


def schedule(db, account, symbol, previous, rows, at):
    """Preserve the first missing minute when a new terminal tail jumps ahead."""
    if symbol not in SYMBOLS or not previous:
        return
    points = [previous] + [r[0] for r in rows if r[0] > previous]
    gaps = [(a + MINUTE, b) for a, b in zip(points, points[1:]) if b > a + MINUTE]
    if not gaps:
        return
    start, first = gaps[0][0], gaps[-1][1]
    ident = key(account, symbol)
    item = db.get(Preference, ident)
    if item and item.value["state"] == "pending":
        item.value = {**item.value, "through": max(item.value["through"], first)}
        return
    values = dict(state="pending", start=start, through=first, attempts=0, next_at=at)
    if item:
        item.value = values
    else:
        db.add(Preference(key=ident, value=values))


def issue(db, acct, at, *, allowed):
    if acct.identity["environment"] != "demo" or not acct.snapshot.get("broker_online"):
        return
    keys = {key(acct.id, s): s for s in SYMBOLS if f"{acct.id}:{s}" in allowed}
    if not keys:
        return
    rows = list(db.scalars(select(Preference).where(Preference.key.in_(keys))))
    for item in sorted(rows, key=lambda r: (r.value["next_at"], r.key)):
        v = item.value
        if v["state"] != "pending" or v["next_at"] > at:
            continue
        # A timed-out page must not consume the remaining recovery window.
        # EA refuses to extrapolate broker time across a UTC weekend.
        day = 86400000
        weekday = (at // day + 3) % 7
        floor = max(((at - 3 * day + MINUTE - 1) // MINUTE) * MINUTE,
                    (at // day - weekday) * day)
        resume = max(floor, v["end"] if v["attempts"] >= 3 else v["start"])
        if resume > v["start"]:
            from ..mt4_continuation import minute_key

            stop = min(resume, v["through"])
            skipped = stop - v["start"]
            tail = db.get(Preference, minute_key(acct.id, keys[item.key]))
            known = {row[0] for row in tail.value["rows"] if v["start"] <= row[0] < stop} if tail else set()
            missing = skipped // MINUTE - len(known)
            v = {**v, "start": v["start"] + skipped, "attempts": 0,
                 "unresolved": v.get("unresolved", 0) + missing, "request_id": None,
                 "response": "timeout" if v.get("request_id") else "outside_window"}
            item.value = v
            if resume >= v["through"]:
                item.value = {**v, "state": "unverified" if v["unresolved"] else "received"}
                continue
        end = min(v["through"], v["start"] + PAGE)
        token = uid()
        item.value = {
            **v,
            "request_id": token,
            "generation": acct.generation,
            "end": end,
            "attempts": v["attempts"] + 1,
            "next_at": at + 30000,
        }
        return dict(
            request_id=token,
            generation=acct.generation,
            symbol=keys[item.key],
            start=v["start"],
            end=end,
        )


def receive(db, acct, reply, at):
    from ..mt4_continuation import minute_key
    from .btc_feed import save_minutes

    item = db.get(Preference, key(acct.id, reply.symbol))
    v = item.value if item else {}
    if (
        acct.identity["environment"] != "demo"
        or reply.generation != acct.generation
        or v.get("generation") != acct.generation
    ):
        fail("STALE_EXECUTOR", "Invalid recovery generation")
    if v.get("state") != "pending" or v.get("request_id") != reply.request_id:
        return  # superseded or duplicate
    tail = db.get(Preference, minute_key(acct.id, reply.symbol))
    if not tail or not acct.snapshot.get("broker_online"):
        return
    start, end = v["start"], v["end"]
    if start < at - 3 * 86400000 or end > at:
        return
    if reply.reason and reply.rows:
        fail("INVALID_MINUTES", "Unconfirmed response must not include prices")
    known = {row[0] for row in tail.value["rows"]}
    fresh = []
    prior = start - 1
    for row in reply.rows:
        t = row[0]
        o, h, low, c = map(Decimal, row[1:])
        if not (prior < t < end and t % MINUTE == 0 and 0 < low <= min(o, c) <= max(o, c) <= h):
            fail("INVALID_MINUTES", "Unexpected recovery row")
        prior = t
        if t not in known:
            fresh.append(row)
            known.add(t)
    if fresh:
        save_minutes(db, acct.id, fresh, at, reply.symbol)
    missing = sum(t not in known for t in range(start, end, MINUTE))
    updated = {**v, "request_id": None, "received": len(fresh), "missing": missing}
    updated["response"] = reply.reason or ("rows" if reply.rows else "empty")
    if not missing or v["attempts"] >= 3:
        updated.update(
            start=end, attempts=0, next_at=at, unresolved=v.get("unresolved", 0) + missing
        )
        if end >= v["through"]:
            updated["state"] = "unverified" if updated["unresolved"] else "received"
    item.value = updated
