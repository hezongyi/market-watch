"""Compare economic state for read-only OMS validation, never for order execution."""

from sqlalchemy import select

from . import models as m
from .domain import ACTIVE, digest, order_hash


def validation_guard(db, acct):
    snap = acct.snapshot
    plan = m.Plan
    assignment = m.Assignment
    command = m.Command
    control = m.PlanControl
    plans = (
        select(
            plan.id,
            plan.version,
            plan.approved_version,
            plan.state,
            control.sequence,
            control.facts["scope_version"].as_integer(),
            m.Revision.spec["steps"][0]["intent"]["symbol"].as_string(),
        )
        .outerjoin(control, control.plan_id == plan.id)
        .outerjoin(
            m.Revision,
            (m.Revision.plan_id == plan.id) & (m.Revision.version == plan.approved_version),
        )
        .where(plan.account_id == acct.id, plan.state != "archived")
    )
    owners = select(
        assignment.position_id, assignment.generation, assignment.plan_id, assignment.version
    ).where(assignment.account_id == acct.id, assignment.ended_at.is_(None))
    pending = select(command.id, command.state, command.updated_at).where(
        command.account_id == acct.id, command.state.in_(ACTIVE)
    )
    # Use the same ticket identity as order edits, plus terms affecting validation.
    orders = sorted(
        (order_hash(o), o.get("gtc"), o.get("expiration"), o.get("swap"), o.get("commission"))
        for o in snap.get("orders", [])
    )
    revisions = sorted(tuple(row) for row in db.execute(plans))
    # Margin is quote-derived for some instruments. Keep its exact value
    # for every open ticket and approved entry that can affect this account.
    symbols = {o["symbol"] for o in snap.get("orders", [])}
    symbols.update(
        row[-1]
        for row in revisions
        if row[3] in {"active", "approved", "paused_entries", "expiring", "expired"}
    )
    instruments = [
        {k: v for k, v in item.items() if k != "margin_per_lot" or item.get("symbol") in symbols}
        for item in snap.get("instruments", [])
    ]
    return digest(
        [
            acct.id,
            acct.generation,
            acct.enabled,
            {k: v for k, v in snap.items() if k.endswith(("_v1", "_v2"))},
            [
                snap.get(k)
                for k in (
                    "broker_halts",
                    "gateway_workflow",
                    "reconcile_next_snapshot",
                    "errors",
                    "ea_build",
                    "agent_build",
                    "closed_net",
                    "balance",
                    "broker_credit",
                    "trading_allowed",
                    "complete",
                    "ea_online",
                    "broker_online",
                )
            ],
            orders,
            instruments,
            revisions,
            sorted(tuple(row) for row in db.execute(owners)),
            sorted(tuple(row) for row in db.execute(pending)),
        ]
    )
