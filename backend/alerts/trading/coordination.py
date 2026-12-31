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
