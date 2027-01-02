"""Deterministic ordering of commands already admitted by their respective rules."""

from decimal import Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from .domain import check_intent

GUARD_WAITS = {"DEPENDENCY_PENDING", "PROTECTION_DISTANCE", "QUOTE_STALE", "SPREAD_LIMIT", "NOT_READY"}


def tier(action, *, group=False, flatten=False, tighten=False, add=False, reprice=False):
    if action == "cancel":
        return 0
    if action == "close":
        return (0.5 if group else 1) if flatten else 3
    if action == "modify" and not reprice:
        return 2 if tighten else 4
    return 5 if add else 6


def candidate_tier(step):
    intent = step.intent
    return tier(intent.action, group=bool(step.targets), flatten=bool(intent.close_remaining and not step.portions),
                tighten=bool(intent.sl or intent.sl_policy != "fixed_v1"), add=step.module == "add",
                reprice=intent.price is not None)


def priority(cmd, orders, evidence=None):
    data = cmd.payload
    order = orders.get(data.get("ticket"), {})
    proof = (evidence or {}).get("coordination", {})
    rank = tier(data["action"], group=proof.get("group",False), flatten=proof.get("flatten", data.get("close_remaining")),
                tighten=data.get("sl") and data.get("sl") != order.get("sl"),
                reprice=data.get("price") is not None,
                add=proof.get("add", cmd.step_id.startswith("si_")))
    tightness = Decimal(0)
    if rank == 2:
        tightness = Decimal(data["sl"]) * (-1 if order.get("order_type") == "buy" else 1)
    return rank, tightness, cmd.updated_at, cmd.id


def next_command(db, acct):
    rows = db.execute(
        select(m.Command, m.RuleRun.evidence)
        .outerjoin(m.RuleRun, (m.RuleRun.account_id == m.Command.account_id)
                   & (m.RuleRun.command_id == m.Command.id))
        .where(m.Command.account_id == acct.id, m.Command.state == "accepted")
    )
    orders = {o["ticket"]: o for o in acct.snapshot.get("orders", [])}
    queue = sorted(rows, key=lambda item: priority(item[0], orders, item[1]))
    if not queue:
        return None
    if len(queue) == 1:
        return queue[0][0]
    at = now_ms()
    for cmd, _ in queue:
        if not (cmd.result or {}).get("waiting_guard") or cmd.generation is not None or at >= cmd.expires_at:
            return cmd
        # Use the current market, not the last preflight status, to arbitrate
        # competing stops. Dispatch still validates ownership and all limits.
        revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
        try:
            check_intent(acct, cmd.payload, at, risk_limit=revision.spec["max_account_risk_usd"])
        except CapabilityError as error:
            if error.code in GUARD_WAITS:
                continue
        return cmd
    return None


def pending_risk(db, acct, plan):
    """Cross-version obligations still outlive the last confirmed closing fill."""
    from .domain import ACTIVE

    if db.scalar(
        select(m.Command.id)
        .where(m.Command.plan_id == plan.id, m.Command.state.in_(ACTIVE))
        .limit(1)
    ):
        return True
    # Entry evidence may belong to a prior approved version. A missing ticket
    # cannot release the plan while its opening quantity remains unaccounted.
    from types import SimpleNamespace

    from .touch import facts

    for version, evidence in db.execute(select(m.ConditionState.version, m.ConditionState.evidence).where(
            m.ConditionState.plan_id == plan.id)):
        if not (data := evidence.get("touch")):
            continue
        subject = SimpleNamespace(id=plan.id, approved_version=version)
        for status, order, cmd in facts(db, acct, subject, data):
            if status in {"pending", "active", "unknown"}:
                return True
            if status == "position" and not db.scalar(select(m.Position.id).where(
                    m.Position.account_id == acct.id, m.Position.source_plan_id == plan.id,
                    m.Position.origin_key == cmd.id, m.Position.ticket == order["ticket"],
                    m.Position.status == "open")):
                return True
    pending = {o["ticket"] for o in acct.snapshot.get("orders", []) if o.get("status") == "pending"}
    return bool(
        pending
        and any(
            ((cmd.result or {}).get("order") or {}).get("ticket") in pending
            for cmd in db.scalars(
                select(m.Command).where(
                    m.Command.plan_id == plan.id, m.Command.state == "succeeded"
                )
            )
        )
    )


def bound_position(db, plan, spec, alias):
    if not alias:
        return None
    if alias in spec.positions:
        return spec.positions[alias]
    state = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
    if state and state.evidence.get("position_id"):
        return state.evidence["position_id"]
    return None


def _step_positions(db, plan, spec, step):
    if step.condition.capture:
        return {bound_position(db, plan, spec, step.id)} - {None}
    if step.module == "add":
        return set()
    if step.targets:
        ids = {bound_position(db, plan, spec, alias) for alias in step.targets}
    else:
        ids = {bound_position(db, plan, spec, step.intent.position_step)}
    return {pid for pid in ids if pid}


def ordered_candidates(db, acct, candidates, preparations):
    """Resolve conflicts before submission, keeping legacy signed order intact."""
    from .group_exit import consume as consume_group

    for index, item in enumerate(candidates):
        item["index"] = index
    selected_reducing = set()
    legacy_reduction = False
    flat_positions = set()
    for item in candidates:
        if item["spec"].schema_version == 2 and item["step"].module == "exit":
            positions = _step_positions(db, item["plan"], item["spec"], item["step"])
            if item["step"].exit_scope:
                selected_reducing |= positions
            else:
                legacy_reduction = legacy_reduction or bool(positions)
            if item["step"].intent.close_remaining:
                flat_positions |= positions
    for item in candidates:
        if item["spec"].schema_version != 2:
            continue
        step = item["step"]
        if step.module == "add":
            # A reducing exit has account-wide priority in this round. An add
            # covered by it is permanently skipped rather than replayed later.
            target = bound_position(db, item["plan"], item["spec"], step.trigger)
            if legacy_reduction or target in selected_reducing:
                consume_group(db, acct, item["plan"], step, "REDUCTION_PRIORITY")
                item["skip"] = True
        elif not step.intent.close_remaining:
            positions = _step_positions(db, item["plan"], item["spec"], step)
            if positions and positions <= flat_positions:
                if step.module != "protection":
                    consume_group(db, acct, item["plan"], step, "CLOSE_PRIORITY")
                item["skip"] = True
    effective = [item for item in candidates if not item.get("skip")
                 and item["plan"].state != "stopped"]

    def key(item):
        plan, spec, step = item["plan"], item["spec"], item["step"]
        if spec.schema_version != 2:
            # Legacy approvals explicitly ordered their steps.
            return (0, item["index"])
        if step.condition.capture:
            sign = -1 if step.intent.order_type.startswith("buy") else 1
            return (1, 2, sign * Decimal(item["current"]["stop"]), 0, step.priority, "", step.id, plan.id)
        tier = candidate_tier(step)
        if step.portions:
            queue = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
            if queue and queue.evidence.get("tightened_first"):
                tier = 1.5
        alias = step.trigger or step.intent.position_step
        binding = db.get(m.ConditionState, (plan.id, plan.approved_version, alias)) if alias else None
        position_id = (binding.evidence.get("position_id") if binding else None) or \
            spec.positions.get(alias) or (spec.positions.get(step.trigger) if step.trigger else None) or ""
        approval = db.get(m.Revision, (plan.id, plan.approved_version))
        approval_at = approval.approved_at or 0
        tightness = Decimal(0)
        if step.module == "protection" and binding:
            anchor = binding.evidence.get("anchor") or {}
            if anchor:
                tightness = Decimal((item["current"] or {}).get("stop") or step.intent.sl or anchor.get("open_price", "0")) * (
                    -1 if anchor.get("order_type") == "buy" else 1)
        if spec.opening_policy and step.module == "entry" and plan.id in preparations:
            return (1, tier, tightness, preparations[plan.id].value.get("opening",{}).get("window") or spec.opening_policy.get("window") or spec.opening_policy["deadline"],
                    preparations[plan.id].value.get("started_at") or approval_at, plan.id, step.id, plan.id)
        return (1, tier, tightness, approval_at, step.priority, position_id, step.id, plan.id)

    return sorted(effective, key=key)
