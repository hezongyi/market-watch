"""Recompute an approved rolling entry from current evidence, never the draft price."""

from decimal import Decimal

from . import candle_stop, entry_signal, managed_exit
from .candle_capture import capture_period
from .domain import fail
from .entry_session import require_pending
from .order_target import budget_entry, contract


def projection(db, acct, step, at):
    source = step.condition.signal
    bars = managed_exit.candles_covering(db, source, step.intent.symbol, at, source.points[0].start)
    return entry_signal.rolling_target(db, source, bars, at, contract(acct, step.intent))


def target(db, acct, plan, spec, step, at, live=None):
    source = step.condition.signal
    policy = source.trend_pending_v1
    if policy.invalidation or policy.missed != "wait":
        fail("CONDITION_REQUIRED", "当前执行器尚不支持高级越价或失效策略")
    if plan.state != "active" or plan.version != plan.approved_version or acct.id != plan.account_id:
        fail("NOT_APPROVED", "请核对当前账户与计划版本")
    until = spec.entry_deadline // 60000 * 60000
    if at >= until:
        fail("ENTRY_DEADLINE", "已达到券商挂单截止时间")
    require_pending(db, acct, step, at)
    comparison = entry_signal.verify_source(db, acct, step, at)
    line = projection(db, acct, step, at)
    start, end = capture_period(at, source.timeframe, source.calendar)
    deadline = min(at + 30000, end, until)
    payload = step.intent.model_dump(mode="json", exclude_unset=True)
    payload.update(price=line["price"], pending_until=until)
    entry_signal.check_pending_side(payload, acct.snapshot["quotes"].get(step.intent.symbol), at)
    evidence = dict(trend=line, comparison=comparison, period_start=start, period_end=end)
    if step.initial_stop_v1:
        stop = candle_stop.resolve_entry(db, acct, plan, step, at)
        payload.update(sl=stop["sl"], entry_policy="fixed_v1")
        evidence["initial_stop"] = stop
        deadline = min(deadline, capture_period(at, step.initial_stop_v1.timeframe, step.stop_source.calendar)[1])
    budget = budget_entry(acct, spec, step, payload, at, replacing=live)
    payload["lots"] = budget["lots"]
    evidence.update(budget=budget, execution_deadline=deadline)
    return payload, evidence


def recheck(db, acct, plan, spec, cmd, at):
    payload, evidence = target(db, acct, plan, spec, spec.steps[0], at)
    if (cmd.version != plan.approved_version or not at < cmd.expires_at <= evidence["execution_deadline"]
            or any(payload.get(k) != cmd.payload.get(k) for k in ("symbol", "order_type", "pending_until"))
            or any(Decimal(payload.get(k) or 0) != Decimal(cmd.payload.get(k) or 0)
                   for k in ("price", "sl", "tp", "lots"))):
        fail("CAPTURE_REQUOTE", "趋势线目标或风险额度已变化，等待重新计算")
