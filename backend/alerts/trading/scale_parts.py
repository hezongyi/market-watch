"""Persist each ticket under one scale opportunity. Project one command for dispatch."""

from decimal import Decimal as D

from ..capabilities.context import CapabilityError
from . import models as m
from .domain import ACTIVE, fail
from .scale_math import fmt
from .scale_review import parts

FIELDS = ("command", "opening", "request", "pending", "partial", "cancel")


def project(state, leg):
    for key in FIELDS:
        state.pop(key, None)
    state.update(leg)


def capture(state):
    return {k: state[k] for k in FIELDS if k in state}


def save(state):
    request = state["request"]
    if not request.get("batch"):
        return
    batch = state.setdefault("batch", dict(id=request["batch"], legs=[]))
    legs = batch["legs"]
    for i, leg in enumerate(legs):
        if leg["opening"] == state["opening"]:
            legs[i] = capture(state)
            return
    legs.append(capture(state))


def reserve(batch):
    lots = risk = D(0)
    for leg in batch["legs"]:
        partial = leg.get("partial")
        lots += D(partial["remaining"] if partial else leg["request"]["lots"])
        risk += D((partial or leg["request"])["risk"])
    unsent = D(0)
    if not batch.get("triggered") and not batch.get("sealed") and not batch.get("hold"):
        request = batch["legs"][-1]["request"]
        remaining = D(request["total_lots"]) - lots
        if risks := request.get("ticket_risks"):
            unsent = sum(map(D, risks[len(batch["legs"]) :]), D(0))
        else:
            unsent = remaining * D(request["risk"]) / D(request["lots"])
        lots += remaining
    return dict(
        lots=fmt(lots),
        risk=fmt(risk + unsent),
        unsent_risk=fmt(unsent),
        count=int(not batch.get("triggered")),
    )


def require_untriggered(db, acct, state):
    """Check source tickets again before a non-safety cancellation or amendment."""
    from sqlalchemy import select

    batch = state["batch"]
    if batch.get("triggered"):
        fail("ADD_LIMIT", "加仓已成交，停止滚动")
    for leg in batch["legs"]:
        if db.scalar(
            select(m.Position.id).where(
                m.Position.account_id == acct.id, m.Position.origin_key == leg["opening"]
            )
        ):
            fail("ADD_LIMIT", "加仓已成交，停止滚动")
        ticket = (leg.get("pending") or {}).get("ticket")
        if not ticket:
            continue
        orders = [o for o in acct.snapshot["orders"] if o["ticket"] == ticket]
        if (
            len(orders) != 1
            or orders[0]["status"] != "pending"
            or any(o["ticket"] == ticket for o in acct.snapshot.get("history", []))
        ):
            fail("DEPENDENCY_PENDING", "加仓挂单待核实")


def settle_all(db, acct, plan, step, state, at):
    from .scale_engine import settle

    batch = state.pop("batch")
    cancel = state.get("cancel")
    error = None
    active = []
    selected = None
    for leg in batch["legs"]:
        project(state, leg)
        if cancel and not state.get("partial"):
            state["cancel"] = cancel
        old_fill = state.get("last_fill")
        try:
            settle(db, acct, plan, step, state, at)
        except CapabilityError as exc:
            error = exc
            selected = capture(state)
        if old_fill != state.get("last_fill") or state.get("partial"):
            batch["triggered"] = True
        if state.get("command"):
            active.append(capture(state))
        else:
            batch["sealed"] = True
    if active:
        if batch.get("triggered"):
            for leg in active:
                if leg.get("cancel") in {"BATCH_ENDED", "RESIZE"}:
                    leg.pop("cancel")
        batch["legs"] = active
        state["batch"] = batch
        current = next(
            (leg for leg in active if db.get(m.Command, leg["command"]).state in ACTIVE), None
        )
        project(
            state, current or selected or next((x for x in active if x.get("cancel")), active[0])
        )
        if not error and batch.get("sealed") and not batch.get("triggered"):
            state.setdefault("cancel", "BATCH_ENDED")
    else:
        project(state, {})
        state["last_batch"] = batch["id"]
    if error:
        raise error


def prepare(spec, step, state, request, rule, batch_id):
    from .touch import allocate

    amounts = allocate(request["lots"], parts(spec, step.condition.scale), rule)
    batch = state.get("batch")
    i = 0
    if batch:
        if batch.get("triggered") or batch.get("sealed"):
            return False
        legs = batch["legs"]
        if any(not x.get("pending") for x in legs):
            return False
        if any(
            x["request"][k] != request[k] for x in legs for k in ("mode", "opportunity", "kind")
        ):
            return False
        batch_id = batch["id"]
        target = request["target"]
        for leg in legs:
            pending = leg["pending"]
            if any(D(pending[k]) != D(target[k]) for k in ("price", "sl")):
                project(state, leg)
                i = leg["request"]["part"]
                break
        else:
            i = len(legs)
            if i >= len(amounts):
                return False
            project(state, {})
    request.update(
        batch=batch_id, part=i, total_lots=request["lots"], lots=amounts[i], amounts=amounts
    )
    return True


def validate(db, acct, plan, spec, step, state, request, payload, rule, tickets):
    from .domain import order_hash
    from .pending_capabilities import missing
    from .touch import allocate, enabled

    count = parts(spec, step.condition.scale)
    if not count:
        return D(request["lots"])
    if not enabled(acct):
        fail("TOUCH_UNAVAILABLE", "当前账户未开放触价加仓")
    mode = request["mode"]
    policy = step.condition.scale
    kind = "limit" if mode == "daily" and policy.daily == "limit" else "stop"
    if (
        mode not in {"once", "daily"}
        or not getattr(policy, mode)
        or request["kind"] != kind
        or not request.get("batch")
        or payload["action"] not in {"modify", "open"}
        or payload["action"] == "open"
        and (
            payload.get("order_type") != step.intent.order_type + "_" + kind
            or payload.get("lots") != request["lots"]
            or payload.get("pending_until") != request["deadline"]
        )
    ):
        fail("INVALID_SCALE", "加仓只允许获批触价挂单")
    if missing(acct.snapshot, step.intent.order_type + "_" + kind):
        fail("PENDING_EXPIRY_UNVERIFIED", "加仓需要终端、桥接均能核实票据身份、成交与原生到期")
    amounts = allocate(request["total_lots"], count, rule)
    i = request["part"]
    if amounts != request["amounts"] or not 0 <= i < len(amounts) or amounts[i] != request["lots"]:
        fail("ADD_LIMIT", "加仓份数已变化")
    batch = state.get("batch")
    if batch:
        require_untriggered(db, acct, state)
        if batch["id"] != request["batch"] or batch.get("triggered") or batch.get("sealed"):
            fail("ADD_LIMIT", "加仓已触发或结束")
        for leg in batch["legs"]:
            if leg["request"]["part"] == i:
                continue
            opening = db.get(m.Command, leg["opening"])
            cmd = db.get(m.Command, leg["command"])
            ticket = (leg.get("pending") or {}).get("ticket")
            orders = [o for o in acct.snapshot["orders"] if o["ticket"] == ticket]
            if (
                not ticket
                or len(orders) != 1
                or orders[0]["status"] != "pending"
                or opening.account_id != acct.id
                or cmd.account_id != acct.id
                or opening.plan_id != plan.id
                or cmd.plan_id != plan.id
                or opening.version != plan.approved_version
                or cmd.version != plan.approved_version
                or cmd.state != "succeeded"
                or order_hash(orders[0]) != order_hash(cmd.result["order"])
                or any(o["ticket"] == ticket for o in acct.snapshot.get("history", []))
            ):
                fail("DEPENDENCY_PENDING", "其他加仓分票状态已变化")
            tickets.add(ticket)
    from .ticket_terms import capacity

    replace = {x["pending"]["ticket"] for x in (batch or {}).get("legs", []) if x.get("pending")}
    capacity(db, acct, len(amounts), plan=plan, replace=replace)
    return D(request["total_lots"])


def incremental_lots(request, state):
    if not request.get("batch"):
        return D(request["lots"])
    # Other pending tickets are already included in account and group exposure.
    return D(request["total_lots"]) - sum(
        D(x["request"]["lots"])
        for x in state.get("batch", {}).get("legs", [])
        if x["request"]["part"] != request["part"]
    )


def batch_costs(acct, request, state, symbol, unit, at):
    from .money import usd_rate
    from .opening_policy import commission_rate
    from .ticket_terms import costs

    rate = commission_rate(acct, symbol) * usd_rate(acct, at)
    quote = costs(acct, symbol, request["amounts"], unit, rate, at)
    risks = quote["ticket_risks"]
    if "risk" not in request:
        request["ticket_risks"] = risks
    elif request.get("ticket_risks") and any(
        D(a) != D(b) for a, b in zip(risks, request["ticket_risks"], strict=True)
    ):
        fail("RISK_LIMIT", "分票风险变化，请重新核实")
    other = {leg["request"]["part"] for leg in state.get("batch", {}).get("legs", [])} - {
        request["part"]
    }
    additional = sum(D(v) for i, v in enumerate(risks) if i not in other)
    return D(risks[request["part"]]), D(quote["worst_risk"]), additional
