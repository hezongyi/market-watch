"""Generate observations toward a requested level, never manufacture a fill."""

from decimal import Decimal

from ..composite_series import period
from ..domain import Calendar, scheduled_open
from ..storage import instant
from ..trading import models as m
from .example import HOUR

TICK = Decimal("0.00001")


def protective_level(runtime, ticket):
    with runtime.factory.begin() as db:
        pos = db.query(m.Position).filter_by(ticket=ticket, status="open").one()
        assignment = db.query(m.Assignment).filter_by(position_id=pos.id, ended_at=None).one()
        rev = db.get(m.Revision, (assignment.plan_id, assignment.version))
        for step in rev.spec["steps"]:
            if step["intent"].get("sl_policy") == "entry_break_even_v1":
                return Decimal(step["condition"]["threshold"])
    raise ValueError("No break-even threshold")


def orders(runtime):
    return runtime.terminal.snapshot()["orders"]


def target(runtime, params):
    ticket = params["ticket"]
    order = next((o for o in orders(runtime) if o["ticket"] == ticket), None)
    if not order:
        raise ValueError("Unknown ticket")
    key = params["target"]
    pending = order["status"] == "pending"
    if (key == "entry") != pending:
        raise ValueError("Target unavailable")
    buy = order["order_type"].startswith("buy")
    price = (
        protective_level(runtime, ticket)
        if key == "protect"
        else Decimal(order[{"entry": "open_price", "sl": "sl", "tp": "tp"}[key]])
    )
    if price <= 0:
        raise ValueError("No price")
    tape = runtime.tape
    q = tape.quotes["EURUSD"]
    bid = Decimal(q["bid"])
    spread = Decimal(q["ask"]) - bid
    goal = price - (spread if buy == pending else 0)
    if goal <= 0 or goal == bid:
        raise ValueError("Already at target")
    if key in {"tp", "protect"} and (goal > bid) != buy:
        raise ValueError("Target already passed")
    trace = []
    actions = []
    for i in range(1, 9):
        value = (bid + (goal - bid) * i / 8).quantize(TICK)
        if value == Decimal(tape.quotes["EURUSD"]["bid"]):
            continue
        tape.advance(tape.at + 1000)
        tape.quote("EURUSD", str(value), str(value + spread))
        actions.extend(runtime.pump())
        trace.append(dict(tape.quotes["EURUSD"]))
        current = next((o for o in orders(runtime) if o["ticket"] == ticket), None)
        if not current or (pending and current["status"] != "pending"):
            break
    return actions, trace


def advance(runtime, params):
    tape = runtime.tape
    unit = params["unit"]
    q = tape.quotes["EURUSD"]
    if unit in ("up", "down"):
        delta = TICK if unit == "up" else -TICK
        tape.advance(tape.at + 1000)
        tape.quote("EURUSD", str(Decimal(q["bid"]) + delta), str(Decimal(q["ask"]) + delta))
        return runtime.pump(), [tape.quotes["EURUSD"]]
    end = (
        period(tape.at, "H1", "ny17")[1]
        if unit == "bar"
        else tape.at + HOUR * {"day": 24, "week": 168}[unit]
    )
    actions = []
    trace = []
    while tape.at < end:
        tape.advance(min(end, (tape.at // 60000 + 1) * 60000))
        if scheduled_open(instant(tape.at), Calendar.NY17):
            tape.quote("EURUSD", q["bid"], q["ask"])
        if tape.at == end or tape.at % HOUR == 0:
            if orders(runtime) or tape.at == end:
                actions.extend(runtime.pump())
            trace.append(dict(at=tape.at, observed_at=tape.quotes["EURUSD"]["observed_at"]))
    return actions, trace
