"""Live data dependencies of approved plans, including unresolved commands."""
from sqlalchemy import select

from ..storage import CompositePreparation, MarketComposite
from . import models as m
from .domain import ACTIVE, fail


def bindings(spec):
    for step in spec["steps"]:
        condition = step.get("condition") or {}
        candle = (condition.get("managed_exit") or {}).get("candle")
        if candle:
            yield candle
        for name in ("capture", "dynamic", "signal", "market"):
            binding = condition.get(name)
            if binding and binding.get("revision_id"):
                yield binding


def pinned(db):
    pending = select(m.Command.plan_id).where(m.Command.state.in_(ACTIVE))
    specs = db.scalars(select(m.Revision.spec).join(m.Plan, (m.Plan.id == m.Revision.plan_id) &
        (m.Plan.approved_version == m.Revision.version)).where(
        m.Plan.state.not_in(("archived", "completed")) | m.Plan.id.in_(pending)))
    return {b["revision_id"] for spec in specs for b in bindings(spec)}


def check_approval(db, spec):
    for binding in sorted(bindings(spec), key=lambda b: b["revision_id"]):
        if binding["composite_id"].startswith("mt4-btc:"):
            continue
        prep = db.get(CompositePreparation, binding["revision_id"], with_for_update=True, populate_existing=True)
        if prep and (prep.state.get("revision_frozen") or db.scalar(select(
                MarketComposite.active_revision_id).where(MarketComposite.id == binding["composite_id"]))
                != binding["revision_id"]):
            fail("SOURCE_BINDING_CHANGED", "行情修订已切换，请重新预览计划")
