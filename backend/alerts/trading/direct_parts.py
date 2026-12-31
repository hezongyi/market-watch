"""Manual market orders share one quote, one generation and one deadline."""

from copy import deepcopy
from decimal import Decimal as D

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from .commands import blocking, register
from .domain import digest, fail
from .schemas import PlanSpec
from .touch import allocate, enabled, facts, progress


def view(db, acct, cmd):
    from .service import command_view

    result = command_view(cmd)
    plan = db.get(m.Plan, cmd.plan_id)
    if plan.state == "direct":
        info = progress(db, acct, plan)
        if info:
            pending = acct.snapshot.get("reconcile_next_snapshot")
            if (
                isinstance(pending, dict)
                and pending.get("direct_part")
                in {item.get("command_id") for item in info["orders"]}
                and D(info["unsent"])
            ):
                info["awaiting_snapshot"] = True
            result["entry_progress"] = info
    return result


def begin(db, acct, plan, spec, q, rule, at):
    if not enabled(acct) or not q.review:
        fail("MANUAL_REVIEW", "多份市价需要本次报价和下单确认")
    if blocking(db, acct.id):
        fail("RECONCILIATION_REQUIRED", "请先核对未决指令")
    payload = spec.steps[0].intent.model_dump(exclude_unset=True, exclude_none=True)
    from .touch import require_gateway
    from .workflow_actions import require_format

    require_gateway(acct)
    require_format(db, 12)
    amounts = allocate(payload["lots"], q.entry_policy.parts, rule)
    if D(q.review.lots) != D(payload["lots"]):
        fail("REVIEW_CHANGED", "手数变化，请重新确认分配")
    data = dict(
        parts=[dict(lots=v) for v in amounts],
        generation=acct.generation,
        deadline=q.review.observed_at + 15_000,
        target=payload,
    )
    row = m.ConditionState(plan_id=plan.id, version=1, step_id="entry", evidence={})
    db.add(row)
    cmd = _submit(
        db, acct, plan, spec, row, data, 0, at, "direct:" + digest([q.idempotency_key])[:40]
    )
    return view(db, acct, cmd)


def _submit(db, acct, plan, spec, row, data, index, at, key):
    from .touch_execution import _part_payload

    part = data["parts"][index]
    payload = _part_payload(data["target"], part)
    if not at < data["deadline"] or data["generation"] != acct.generation or not enabled(acct):
        fail("MANUAL_REVIEW", "本次手动下单已失效，未发部分不再执行")
    cmd = register(
        db,
        acct,
        plan,
        spec,
        spec.steps[0],
        payload,
        at=at,
        request_id=key,
        command_step="entry" if not index else f"manual_{index}",
        intent_hash=digest(payload),
        deadline=data["deadline"],
        evidence={"manual_part": index + 1},
    )
    part["cmd"] = cmd.id
    row.evidence = dict(touch=data)
    db.flush()
    return cmd


def unchanged(status, order, cmd):
    if status != "position" or not cmd:
        return False
    original = cmd.result["order"]
    return order.get("ticket") == original.get("ticket") and all(
        D(order[field]) == D(original[field]) for field in ("lots", "open_price", "sl", "tp")
    )


def advance(db, acct, command_id):
    """Only advance on the first fresh snapshot after a confirmed predecessor."""
    from .service import event

    cmd = db.get(m.Command, command_id)
    plan = db.get(m.Plan, cmd.plan_id)
    row = db.get(m.ConditionState, (plan.id, cmd.version, "entry"))
    data = deepcopy(row.evidence["touch"])
    index = sum(bool(p.get("cmd")) for p in data["parts"])
    if index >= len(data["parts"]) or data["parts"][index - 1]["cmd"] != cmd.id:
        return
    try:
        if (
            cmd.state != "succeeded"
            or blocking(db, acct.id)
            or any(not unchanged(*fact) for fact in facts(db, acct, plan, data)[:index])
        ):
            fail("RECONCILIATION_REQUIRED", "本次已成交持仓待核对")
        rev = db.get(m.Revision, (plan.id, cmd.version))
        spec = PlanSpec.model_validate(rev.spec)
        _submit(db, acct, plan, spec, row, data, index, now_ms(), f"direct-part:{plan.id}:{index}")
    except CapabilityError as exc:
        event(db, acct, "manual_parts_stopped", exc.result(), plan_id=plan.id, command_id=cmd.id)


def check(db, acct, cmd, plan):
    row = db.get(m.ConditionState, (plan.id, cmd.version, "entry"))
    if not row or not (data := row.evidence.get("touch")):
        return
    if (
        not enabled(acct)
        or data["generation"] != acct.generation
        or cmd.expires_at > data["deadline"]
        or cmd.intent_hash != digest(cmd.payload)
        or cmd.id != next((p["cmd"] for p in reversed(data["parts"]) if p.get("cmd")), None)
    ):
        fail("MANUAL_REVIEW", "本次多份市价已停止")
    for status, order, prior in facts(db, acct, plan, data):
        if prior and prior.id != cmd.id and not unchanged(status, order, prior):
            fail("MANUAL_REVIEW", "已成交份额发生变化")
