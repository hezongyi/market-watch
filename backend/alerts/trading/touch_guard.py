"""Each confirmed touch-capture fill owns a separate one-time candle stop."""

from decimal import Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from . import models as m
from .candle_capture import capture_period
from .capture_management import _action_for_ticket, _enqueue, _protect
from .domain import fail
from .handoff import verified_order
from .revisions import owner


def _evaluate(db, acct, plan, spec, row, at, *, sending=False):
    source = spec.steps[0]
    capture = source.condition.capture
    if (
        not spec.touch
        or not capture
        or not capture.protect_fill
        or spec.management_due(at)
        or plan.account_id != acct.id
        or plan.state not in {"active", "paused_entries"}
    ):
        return
    facts = row.evidence
    if not facts.get("position_id"):
        return
    pos = db.get(m.Position, facts["position_id"])
    if not pos or pos.account_id != acct.id or pos.status != "open" or facts.get("transferred_to"):
        return
    grant = owner(db, acct, pos.id)
    if not grant or grant.plan_id != plan.id or grant.version != plan.approved_version:
        return
    run = db.scalar(
        select(m.RuleRun).where(
            m.RuleRun.account_id == acct.id,
            m.RuleRun.plan_id == plan.id,
            m.RuleRun.version == plan.approved_version,
            m.RuleRun.command_id == pos.origin_key,
            m.RuleRun.position_id == pos.id,
            m.RuleRun.rule_id == source.rule_id,
        )
    )
    proof = run.evidence.get("touch_part") if run else None
    if not proof or proof["parent"] != source.id or row.step_id not in {source.id, proof["alias"]}:
        return
    step = source.model_copy(update={"id": row.step_id})
    state = dict((facts.get("fill_guard") or {}).get("state", {}))
    if state.get("protection_status") in {"done", "no_improvement", "failed"}:
        return
    waiting = None
    try:
        live = verified_order(db, acct, pos)
        if Decimal(live["sl"]) <= 0:
            fail("PROTECTION_CHANGED", "请核实当前持仓保护")
        if not state.get("fill_checked"):
            stamp = pos.anchor.get("filled_at_utc")
            if not stamp or stamp > at:
                fail("trigger_candle_unavailable", "等待核实实际成交所属 K 线")
            state.update(
                fill_checked=True,
                trigger_bar_start=capture_period(stamp, capture.timeframe, capture.calendar)[0],
                initial_sl=pos.anchor["sl"],
                trigger_entry=pos.anchor["open_price"],
            )
        _protect(db, acct, plan, spec, step, state, live, at, defer_stop=True)
        if sending and state.get("protection_status") == "candidate":
            payload = _action_for_ticket(
                acct, step, pos.ticket, "modify", sl=state["protection_sl"]
            )
            key = f"touch-guard:{pos.id}:{state['trigger_bar_start']}:{state['protection_sl']}:{state.get('protection_retry', 'first')}"
            cmd = _enqueue(db, acct, plan, spec, step, payload, key, expires_at=at + 30000)
            state.update(protection_status="sent", protection_command_id=cmd.id, status="managing")
    except CapabilityError as exc:
        waiting = exc.code
    guard = dict(version=plan.approved_version, step_id=source.id, state=state)
    # Legacy handoff reads the original entry alias directly, other aliases via fill_guard.
    row.evidence = {
        **facts,
        **(
            {k: v for k, v in state.items() if k not in {"status", "reason"}}
            if row.step_id == source.id
            else {}
        ),
        "ticket": pos.ticket,
        "guard_waiting": waiting,
        "fill_guard": guard,
    }
    if waiting:
        return
    if sending:
        return state.get("protection_status") == "sent"
    if state.get("protection_status") == "candidate":
        return step, dict(stop=state["protection_sl"], touch_guard=True)


def candidates(db, acct, plan, spec, at):
    source = spec.steps[0]
    if not source.condition.capture or not source.condition.capture.protect_fill:
        return
    rows = db.scalars(
        select(m.ConditionState).where(
            m.ConditionState.plan_id == plan.id,
            m.ConditionState.version == plan.approved_version,
            m.ConditionState.evidence["position_id"].as_string().is_not(None),
        )
    )
    for row in rows:
        if item := _evaluate(db, acct, plan, spec, row, at):
            yield item


def submit(db, acct, plan, spec, alias, at):
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
    return bool(row and _evaluate(db, acct, plan, spec, row, at, sending=True))
