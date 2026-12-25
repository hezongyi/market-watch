"""Bounded source repair outbox. Never call providers inside an account transaction."""

import logging

from sqlalchemy import select

from ..live_window import lower_bound
from ..storage import (
    CompositePreparation,
    CompositeRevision,
    MarketComposite,
    MarketDataset,
    Preference,
    RealtimeMapping,
    now_ms,
    transaction,
)
from . import models as m
from .domain import digest
from .entry_quality import grant
from .schemas import PlanSpec

PREFIX = "oms.candle-recheck."


def enqueue(db, source, acct, plan, step, context, at, deadline, revision):
    if not context.get("gap") or at >= deadline or acct.identity.get("environment") != "demo":
        return None
    start, end = context["gap"]
    bound = db.get(CompositeRevision, source.revision_id)
    if (
        not bound
        or bound.composite_id != source.composite_id
        or bound.mapping_id != source.mapping_id
    ):
        return "outside_window"
    start = max(start, bound.seam, lower_bound(at))
    start = ((start + 59999) // 60000) * 60000
    if not start < end <= at or end - start > 86400000:
        return "outside_window"
    mapping = db.get(RealtimeMapping, bound.mapping_id)
    target = db.get(MarketDataset, mapping.target_dataset_id) if mapping else None
    if not target or target.identity.get("source") == "mt4":
        return "terminal_only"
    scope = db.get(MarketComposite, bound.composite_id).permission_scope
    if scope != "workspace:default" or mapping.permission_scope != scope:
        return "outside_window"
    key = PREFIX + digest([scope, source.revision_id, start, end])
    # Serialize dedupe using the existing source revision. A failed claim never blocks an entry worker.
    locked = db.scalar(
        select(CompositeRevision)
        .where(CompositeRevision.id == bound.id)
        .with_for_update(skip_locked=True)
    )
    if not locked:
        return "busy"
    row = db.get(Preference, key)
    prev = row.value if row else {}
    if prev.get("until", 0) > at and prev.get("status") == "queued":
        return "queued"
    if prev.get("status") == "claimed" and at - prev["claimed_at"] < 60000:
        return "queued"
    recent = [e for e in prev.get("attempts", []) if at - e[0] < 3600000]
    used = prev.get("used", 0) if prev.get("input") == revision else 0
    if recent and at - recent[-1][0] < 60000:
        return prev.get("status", "limited")
    if len(recent) >= 3 or used >= 2:
        return "limited"
    value = dict(
        input=revision,
        used=used + 1,
        status="queued",
        start=start,
        end=end,
        until=deadline,
        attempts=recent + [[at, revision]],
        plan=plan.id,
        version=plan.approved_version,
        revision=source.revision_id,
        account=acct.id,
        token=digest([key, revision, at]),
    )
    if row:
        row.value = value
    else:
        db.add(Preference(key=key, value=value))
    db.flush()
    return "queued"


def claim(db, at):
    row = db.scalar(
        select(Preference)
        .where(
            Preference.key.startswith(PREFIX), Preference.value["status"].as_string() == "queued"
        )
        .order_by(Preference.key)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if not row:
        return None
    v = row.value
    row.value = {**v, "status": "skipped"}
    if at >= v["until"]:
        return None
    acct = db.get(m.Account, v["account"])
    plan = db.get(m.Plan, v["plan"])
    if (
        not acct
        or not plan
        or plan.account_id != acct.id
        or plan.state != "active"
        or plan.approved_version != v["version"]
    ):
        return None
    rev = db.get(m.Revision, (plan.id, plan.approved_version))
    step = PlanSpec.model_validate(rev.spec).steps[0]
    source = step.condition.signal
    state = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
    prep = db.get(CompositePreparation, v["revision"])
    if not (
        prep
        and prep.input_revision == v["input"]
        and prep.status == "queried"
        and source
        and source.quality
        and source.quality.plan_id == plan.id
        and source.revision_id == v["revision"]
        and state
        and state.evidence.get("pending_bar") is not None
        and not state.evidence.get("frozen_trigger")
        and grant(db, acct, plan.id, step, at) == source.quality.policy
    ):
        return None
    row.value = {**v, "status": "claimed", "claimed_at": at}
    return row.key, source.composite_id, v


def pump():
    from .. import runtime_health
    from ..composite_recheck import recheck
    from ..history_sources import HistorySources

    try:
        with transaction() as db:
            runtime_health.assert_current(db)
            work = claim(db, now_ms())
        if not work:
            return
        key, composite, v = work
        result = "unavailable"
        adapter = HistorySources()
        try:
            report = recheck(
                composite,
                v["revision"],
                dict(request_id=v["token"], start=v["start"], end=v["end"]),
                adapter,
            )
            if report["accepted"]:
                result = "updated" if report["observations"] else "unconfirmed"
        except ValueError:
            result = "limited"
        except Exception as error:
            logging.getLogger(__name__).warning(
                "oms_quality_adapter_failed type=%s", type(error).__name__
            )
        finally:
            adapter.close()
        with transaction() as db:
            row = db.get(Preference, key, with_for_update=True)
            if row and row.value["token"] == v["token"]:
                row.value = {**row.value, "status": result, "finished_at": now_ms()}
    except Exception as error:
        logging.getLogger(__name__).warning(
            "oms_quality_recheck_failed type=%s", type(error).__name__
        )
