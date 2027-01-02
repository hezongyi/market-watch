"""EURUSD teaching model. Bid bars are immutable, Ask and fills are estimates."""

from decimal import Decimal

from sqlalchemy import select

from .. import storage as st
from ..domain import Calendar, scheduled_open
from ..trading import models as m
from .playback import load_prefix

MODEL = "eurusd-m1-v1"
SPREAD = Decimal("0.00010")
MINUTE = 60000


def mark(tape, bid):
    tape.quotes["EURUSD"] = dict(
        bid=str(bid), ask=str(bid + SPREAD), observed_at=tape.at, broker_time=str(tape.at)
    )


def transition(bar, orders, protections):
    """Return one provable bid trigger across sibling tickets, or stop before the bar."""
    low, high, first = (Decimal(bar[k]) for k in ("low", "high", "open"))
    hits = set()
    for o in orders:
        buy = o["order_type"].startswith("buy")
        offset = Decimal(0) if buy else SPREAD
        entry = Decimal(o["open_price"])
        pending = o["status"] == "pending"
        if pending:
            level = entry - (SPREAD if buy else 0)
            above = buy == o["order_type"].endswith("_stop")
            if high < level if above else low > level:
                continue
            hits.add(("entry", max(first, level) if above else min(first, level)))
        sl, tp = Decimal(o["sl"]), Decimal(o["tp"])
        if sl and (low + offset <= sl if buy else high + offset >= sl):
            hits.add(("sl", min(first, sl - offset) if buy else max(first, sl - offset)))
        if tp and (high + offset >= tp if buy else low + offset <= tp):
            hits.add(("tp", max(first, tp - offset) if buy else min(first, tp - offset)))
        for side, threshold in protections.get(o["ticket"], ()):
            if side != buy or (not pending and sl and (sl >= entry if buy else sl <= entry)):
                continue
            if high + offset >= threshold if buy else low + offset <= threshold:
                if low + offset <= entry if buy else high + offset >= entry:
                    return None, "保本触发与回撤的顺序无法判断"
                hits.add(
                    (
                        "protect",
                        max(first, threshold - offset) if buy else min(first, threshold - offset),
                    )
                )
    if len(hits) > 1:
        return None, "同分钟入场、保护或退出顺序无法判断"
    return next(iter(hits))[1] if hits else None, None


def assigned_steps(spec, pid):
    positions = spec.get("positions") or {}
    return [
        step
        for step in spec["steps"]
        if not positions or (pid and positions.get(step["intent"].get("position_step")) == pid)
    ]


def terms(orders):
    return {
        order["ticket"]: tuple(order.get(k) for k in ("status", "lots", "open_price", "sl", "tp"))
        for order in orders
    }


def rules(runtime):
    from ..trading import service, watch_scope, workflow
    from .example import ACCOUNT

    protections = {}
    waiting = False
    with runtime.factory.begin() as db:
        positions = {
            p.ticket: p.id
            for p in db.scalars(select(m.Position).where(m.Position.status == "open"))
        }
        for row in workflow.read(db, service.account(db, ACCOUNT)):
            wf = row["workflow"]
            plan = db.get(m.Plan, row["id"])
            if not plan.approved_version or wf["group"] == "ended":
                continue
            tickets = wf["watch_orders"]
            waiting |= not tickets or wf["group"] != "watching"
            spec = db.get(m.Revision, (plan.id, plan.approved_version)).spec
            scope = watch_scope.current(db, plan)
            for order in tickets:
                ticket = order["ticket"]
                pid = positions.get(ticket)
                effective = (
                    scope.spec
                    if scope and pid and pid in scope.spec["positions"].values()
                    else spec
                )
                steps = assigned_steps(effective, pid)
                protections[ticket] = [
                    (s["condition"]["kind"] == "at_or_above", Decimal(s["condition"]["threshold"]))
                    for s in steps
                    if s["intent"].get("sl_policy") == "entry_break_even_v1"
                ]
    return protections, waiting


def record_gap(practice, t, phase):
    stats = practice.setdefault("gaps", {}).setdefault(phase, {"first": t, "minutes": 0})
    stats.update(last=t, minutes=stats["minutes"] + 1)


def advance(runtime, page):
    tape = runtime.tape
    actions = []
    protections, waiting = rules(runtime)

    def sync_quote(t):
        from .example import heartbeat, sync

        q = tape.quotes["EURUSD"]
        if q["observed_at"] == t:
            runtime.terminal.match("EURUSD", Decimal(q["bid"]), Decimal(q["ask"]), value_only=True)
        with runtime.factory.begin() as db:
            heartbeat(db)
            sync(db, runtime.terminal)

    def stop(t, reason):
        sync_quote(t)
        return actions, dict(at=t, reason=reason)

    bars = {b["start"]: b for b in page["bars"]}
    for t in range(tape.at, page["at"], MINUTE):
        bar = bars.get(t)
        if not scheduled_open(st.instant(t), Calendar.NY17):
            if bar:
                return stop(t, "行情与交易时段冲突，无法判断")
            tape.advance(t + MINUTE)
            continue
        if not bar and getattr(tape, "allow_gaps", False):
            if t - MINUTE in bars:
                sync_quote(t)
            record_gap(runtime.practice, t, "play")
            tape.advance(t + MINUTE)
            continue
        if not bar:
            return stop(t, "缺少已确认分钟柱，无法判断")
        before = runtime.terminal.snapshot()["orders"]
        trigger, reason = transition(bar, before, protections)
        if reason:
            return stop(t, reason)
        reopening = tape.quotes["EURUSD"]["observed_at"] < t
        check_open = reopening or waiting
        if check_open:
            first = Decimal(bar["open"])
            mark(tape, first)
            runtime.terminal.match("EURUSD", first, first + SPREAD)
            actions.extend(runtime.pump())
            after = runtime.terminal.snapshot()["orders"]
            protections, waiting = rules(runtime)
            if trigger == first:
                trigger = None
            if terms(before) != terms(after):
                later, uncertain = transition(bar, after, protections)
                if trigger is not None or later is not None or uncertain:
                    return stop(t, "开盘复核改变挂单或保护，分钟内触发顺序无法判断")
        if trigger is not None:
            mark(tape, trigger)
            runtime.terminal.match("EURUSD", trigger, trigger + SPREAD)
            actions.extend(runtime.pump())
        load_prefix(
            tape, dict(at=t + MINUTE, bars=[bar], symbol="EURUSD"), prune=t + MINUTE == page["at"]
        )
        close = Decimal(bar["close"])
        mark(tape, close)
        if check_open or trigger is not None or tape.at % 3600000 == 0 or tape.at == page["at"]:
            runtime.terminal.match("EURUSD", close, close + SPREAD, value_only=True)
            actions.extend(runtime.pump())
            protections, waiting = rules(runtime)
    return actions, None
