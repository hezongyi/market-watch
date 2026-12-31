"""Capacity checks and whole-opportunity sizing with ticket-level commissions."""

from decimal import ROUND_CEILING, ROUND_DOWN
from decimal import Decimal as D

from sqlalchemy import select

from ..config import settings
from . import models as m
from .domain import fail
from .money import usd_rate
from .touch import allocate


def terms(acct):
    return settings.oms_ticket_terms.get(getattr(acct, "id", None))


def minimum(acct, symbol):
    config = terms(acct)
    return config.minimum_fee.get(symbol, D(0)) if config else D(0)


def reserved_slots(db, acct, exclude=None):
    from .touch import facts

    held = 0
    query = (
        select(m.Plan, m.ConditionState)
        .join(m.ConditionState, m.ConditionState.plan_id == m.Plan.id)
        .where(
            m.Plan.account_id == acct.id,
            m.Plan.approved_version == m.ConditionState.version,
            m.Plan.state.in_(("active", "paused_entries")),
            m.Plan.id != exclude,
        )
    )
    live = {o["ticket"] for o in acct.snapshot.get("orders", [])}
    for other, row in db.execute(query):
        evidence = row.evidence or {}
        if batch := evidence.get("touch"):
            rows = facts(db, acct, other, batch)
            frozen = (
                other.state != "active"
                or batch.get("triggered")
                or batch.get("refused")
                or batch.get("breach")
                or batch.get("withdrawn")
                or any(s in {"position", "closed"} or o.get("filled_lots") for s, o, _ in rows)
            )
            for status, order, cmd in rows:
                if status in {"active", "unknown"} and (
                    order.get("ticket") not in live or order.get("unknown_lots")
                ):
                    held += 1
                elif not frozen and (
                    status == "unsent" or (status == "rejected" and cmd and cmd.generation is None)
                ):
                    held += 1
        if (batch := evidence.get("batch")) and isinstance(batch, dict) and batch.get("legs"):
            legs = batch["legs"]
            held += sum(
                not leg.get("partial") and (leg.get("pending") or {}).get("ticket") not in live
                for leg in legs
            )
            if not any(batch.get(k) for k in ("sealed", "triggered", "hold")):
                held += len(legs[0]["request"]["amounts"]) - len(legs)
    return held


def remaining_slots(db, acct):
    config = terms(acct)
    ceiling = min(
        [10000]
        + (
            [v for v in (config.order_limit, config.managed_limit) if v is not None]
            if config
            else []
        )
    )
    return max(0, ceiling - len(acct.snapshot.get("orders", [])) - reserved_slots(db, acct))


def capacity(db, acct, count, *, plan=None, replace=(), managed=0):
    """Every pending ticket may fill. Never shrink a batch to fit a slot limit."""
    config = terms(acct)
    replace = set(replace or ())
    snapshot = acct.snapshot
    occupied = {o["ticket"] for o in snapshot.get("orders", [])} - replace
    needed = len(occupied) + count + reserved_slots(db, acct, plan.id if plan else None)
    # The wire snapshot and a single management plan have their own schema bounds.
    if needed > 10000 or (
        config and config.order_limit is not None and needed > config.order_limit
    ):
        fail("ORDER_CAPACITY", "账户委托与持仓容量不足，不能减少份数代替确认")
    if config and config.managed_limit is not None and needed > config.managed_limit:
        fail("MANAGEMENT_CAPACITY", "账户可管理持仓数不足，请修改份数")
    if plan:
        own = set(
            db.scalars(
                select(m.Position.ticket)
                .join(m.Assignment, m.Assignment.position_id == m.Position.id)
                .where(
                    m.Assignment.plan_id == plan.id,
                    m.Assignment.version == plan.approved_version,
                    m.Assignment.ended_at.is_(None),
                    m.Position.account_id == acct.id,
                    m.Position.status != "closed",
                )
            )
        )
        managed = max(managed, len(own - replace))
    if managed + count > 30:
        fail("MANAGEMENT_CAPACITY", "本次计划可管理持仓数不足，请核对持仓和份数")


def costs(acct, symbol, amounts, unit, rate, at):
    """unit and rate are USD per lot, excluding and including only fees respectively."""
    floor = minimum(acct, symbol)
    if floor:
        floor *= usd_rate(acct, at)
    charges = [max(floor, D(q) * rate) for q in amounts]
    risks = [D(q) * unit + charge for q, charge in zip(amounts, charges, strict=True)]
    return dict(
        worst_risk=format(sum(risks), "f"),
        fee_usd=format(sum(charges), "f"),
        ticket_risks=[format(v, "f") for v in risks],
        ticket_fees=[format(v, "f") for v in charges],
    )


def size_with_fees(acct, rule, parts, lots, unit, rate, available, at, *, dynamic):
    """Binary search legal total lot units. Actual split count may change at each step."""
    step = D(rule["lot_step"])

    def evaluate(value):
        amounts = allocate(value, parts, rule)
        return costs(acct, rule["symbol"], amounts, unit, rate, at)

    full = evaluate(lots)
    if D(full["worst_risk"]) <= available:
        return lots, full
    if not dynamic:
        fail("RISK_LIMIT", "固定手数含逐票费用超过预算")
    left = int((D(rule["lot_min"]) / step).to_integral_value(rounding=ROUND_CEILING))
    right = int(lots / step) - 1
    best = None
    while left <= right:
        mid = (left + right) // 2
        quote = evaluate(step * mid)
        if D(quote["worst_risk"]) <= available:
            best = (step * mid, quote)
            left = mid + 1
        else:
            right = mid - 1
    if best is None:
        fail("SHARE_UNEXECUTABLE", "最低一票含费用超过预算")
    return best


def bind_limits(parts, total, budget):
    """Share only the residual approval after reserving each ticket's actual risk."""
    risks = budget.get("ticket_risks")
    if not risks:
        for part in parts:
            part.pop("limit_usd", None)
            part.pop("risk_usd", None)
        return
    slack = D(total["max_loss_usd"]) - sum(map(D, risks))
    if slack < 0 or len(parts) != len(risks):
        fail("RISK_LIMIT", "分票风险超过批准额度")
    for part, risk in zip(parts, risks, strict=True):
        limit = D(risk) + slack * D(part["lots"]) / D(total["lots"])
        limit = limit.quantize(D("0.0000000001"), rounding=ROUND_DOWN)
        if limit < D(risk):
            fail("RISK_LIMIT", "逐票风险无法在金额精度内安全分配")
        part.update(limit_usd=format(limit, "f"), risk_usd=risk)


def verify_limits(parts, total, budget):
    expected = [dict(p) for p in parts]
    bind_limits(expected, total, budget)
    if expected != parts:
        fail("CAPTURE_REQUOTE", "逐票风险已变化，等待重新核对")
