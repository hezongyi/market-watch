"""A protection-only revision can coexist with an older unfilled entry grant."""
from ..storage import now_ms
from . import models as m
from .domain import digest, fail
from .schemas import PlanSpec


def current(db, plan):
    control = db.get(m.PlanControl, plan.id)
    if not control or control.facts.get("scope_parent") != plan.approved_version:
        return None
    revision = db.get(m.Revision, (plan.id, control.facts["scope_version"]))
    if not revision or not revision.approved_at or revision.account_id != plan.account_id:
        fail("RECONCILIATION_REQUIRED", "部分成交保护授权待核实")
    return revision


def scoped_id(version, step_id):
    return "wp_" + digest([version, step_id])[:32]


def approve(db, acct, plan, revision, check):
    from .service import event, plan_view
    from .workflow_actions import record

    if not check.get("watch_protection") or revision.approved_at:
        fail("REVIEW_CHANGED", "请重新核对当前持仓范围")
    revision.approved_at = now_ms()
    # Keep original entry ownership and ticket references intact. All unfilled
    # siblings (including a subsequent fill) retain the original signed terms.
    for action in check["steps"]:
        if action["state"] in {"completed", "preserved"}:
            db.add(m.ConditionState(plan_id=plan.id, version=plan.approved_version,
                step_id=scoped_id(revision.version, action["step_id"]),
                evidence=dict(confirmed=True, consumed=True, command_id=action.get("command_id"),
                              protection_version=revision.version)))
    record(db, plan, scope_version=revision.version, scope_parent=plan.approved_version,
           watch_protection_version=plan.approved_version)
    event(db, acct, "plan_applied", check, plan_id=plan.id)
    db.flush()
    return plan_view(db, plan)


def project(db, plan, spec, members):
    revision = current(db, plan)
    if not revision:
        return spec
    scope = PlanSpec.model_validate(revision.spec)
    names = {pid: name for _, name, pid in members}
    covered = {names[pid] for pid in scope.positions.values() if pid in names}
    spec.steps = [step for step in spec.steps if not (
        step.module == "protection" and step.intent.position_step in covered)]
    for step in scope.steps:
        pid = scope.positions[step.intent.position_step]
        if pid not in names:
            continue
        step.id = scoped_id(revision.version, step.id)
        step.intent.position_step = names[pid]
        if names[pid] != spec.steps[0].id:
            spec.positions[names[pid]] = pid
        spec.steps.append(step)
    return spec
