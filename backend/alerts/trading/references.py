"""Live data dependencies of approved plans, including unresolved commands."""
from dataclasses import dataclass

from sqlalchemy import select, union

from ..storage import CompositePreparation, MarketComposite
from . import models as m
from .domain import ACTIVE, fail


def bindings(spec):
    if opening := (spec.get("opening_policy_v3") or spec.get("opening_policy_v2")):
        yield opening["source"]
    for step in spec["steps"]:
        if step.get("stop_source"):
            yield {**step["stop_source"],"timeframe": step["initial_stop_v1"]["timeframe"]}
        condition = step.get("condition") or {}
        if (condition.get("scale") or {}).get("initial_stop_v1") and condition.get("market"):
            yield {**condition["market"],"timeframe": condition["scale"]["initial_stop_v1"]["timeframe"]}
        candle = (condition.get("managed_exit") or {}).get("candle")
        if candle:
            yield candle
        for name in ("capture", "dynamic", "signal", "market"):
            binding = condition.get(name)
            if binding and binding.get("revision_id"):
                yield binding
                invalidation = (binding.get("trend_pending_v1") or {}).get("invalidation")
                if invalidation:
                    yield {**binding, "timeframe": invalidation.get("timeframe", "M1")}


@dataclass(frozen=True)
class Requirement:
    account_id: str
    plan_id: str
    version: int
    step_id: str
    timeframe: str
    binding: dict


def requirements(db, accounts=None):
    # Keep the actual command and assignment versions even after reapproval.
    versions = union(
        select(m.Plan.id.label("plan_id"), m.Plan.approved_version.label("version")).where(
            m.Plan.approved_version.is_not(None), m.Plan.state.not_in(("archived", "completed", "expired", "released", "transferred"))),
        select(m.Command.plan_id, m.Command.version).where(m.Command.state.in_(ACTIVE)),
        select(m.Assignment.plan_id, m.Assignment.version).where(m.Assignment.ended_at.is_(None)),
    ).subquery()
    query = select(m.Revision).join(versions, (versions.c.plan_id == m.Revision.plan_id) &
                                    (versions.c.version == m.Revision.version))
    if accounts is not None:
        query = query.where(m.Revision.account_id.in_(accounts))
    for revision in db.scalars(query):
        if opening := (revision.spec.get("opening_policy_v3") or revision.spec.get("opening_policy_v2")):
            yield Requirement(revision.account_id, revision.plan_id, revision.version, revision.spec["steps"][0]["id"],
                              opening["choice"].get("timeframe") or "M1", opening["source"])
        for step in revision.spec["steps"]:
            for binding in bindings({"steps": [step]}):
                yield Requirement(revision.account_id, revision.plan_id, revision.version,
                                  step.get("id", ""), binding.get("timeframe", "H4"), binding)


def pinned(db):
    return {item.binding["revision_id"] for item in requirements(db)}


def check_approval(db, spec):
    for binding in sorted(bindings(spec), key=lambda b: b["revision_id"]):
        if binding["composite_id"].startswith("mt4-btc:"):
            continue
        prep = db.get(CompositePreparation, binding["revision_id"], with_for_update=True, populate_existing=True)
        if prep and (prep.state.get("revision_frozen") or db.scalar(select(
                MarketComposite.active_revision_id).where(MarketComposite.id == binding["composite_id"]))
                != binding["revision_id"]):
            fail("SOURCE_BINDING_CHANGED", "行情修订已切换，请重新预览计划")
