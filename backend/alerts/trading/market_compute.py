"""Bounded Demo computation. Never owns an account lock or submits a trade."""

import logging
import time

from sqlalchemy import select

from .. import composite_aggregates, fixed_indicators, runtime_health
from ..config import settings
from ..market_contracts import DatasetIdentity
from ..observed_indicators import OBSERVED
from ..storage import (
    CompositeAggregateTask,
    CompositePreparation,
    CompositeRevision,
    FixedIndicatorRun,
    MarketComposite,
    MarketDataset,
    Preference,
    RealtimeMapping,
    dedicated_connection,
    now_ms,
    transaction,
)
from .market_binding import belongs
from .models import Account
from .references import requirements


def covers(pairs, account_id, symbol):
    return f"{account_id}:*" in pairs or f"{account_id}:{symbol}" in pairs


def targets(db, pairs):
    accounts = {pair.partition(":")[0] for pair in pairs}
    result = set()
    for demand in requirements(db, accounts):
        acct = db.get(Account, demand.account_id)
        if (
            not acct.enabled
            or acct.identity["environment"] != "demo"
            or demand.timeframe not in ("H1", "H4", "D1")
        ):
            continue
        binding = demand.binding
        rev = db.get(CompositeRevision, binding["revision_id"])
        if (
            not rev
            or rev.composite_id != binding["composite_id"]
            or (
                binding.get("mapping_id") not in (None, rev.mapping_id)
                or binding.get("history_version_id") not in (None, rev.history_version_id)
                or binding.get("calendar") not in (None, rev.rules["aggregation_calendar"])
            )
        ):
            continue
        mapping = db.get(RealtimeMapping, rev.mapping_id)
        head = db.get(MarketComposite, rev.composite_id)
        if (
            not mapping
            or mapping.permission_scope != head.permission_scope
            or head.permission_scope != "workspace:default"
        ):
            continue
        identity = DatasetIdentity.model_validate(
            db.get(MarketDataset, mapping.target_dataset_id).identity
        )
        symbol = identity.provider_symbol
        if covers(pairs, acct.id, symbol) and belongs(acct.id, acct.identity, symbol, identity):
            result.add((acct.id, rev.id, demand.timeframe))
    return sorted(result)


def enqueue(db, job, *, reserved=False):
    from ..publication_wakeup import OMS_CHANNEL, notify
    from ..source_history_store import _insert

    key = "oms.atr." + job.id
    if db.get(Preference, key) is None:
        db.execute(
            _insert(db)(Preference)
            .values(key=key, value={"requested": now_ms(), "reserved": reserved})
            .on_conflict_do_nothing(index_elements=["key"])
        )
        notify(db, OMS_CHANNEL)


def requested(db, revision_id, frame, at):
    # Only OMS requests carry this marker. Never consume arbitrary chart warmup.
    row = db.execute(
        select(FixedIndicatorRun, Preference)
        .join(Preference, Preference.key == "oms.atr." + FixedIndicatorRun.id)
        .where(
            FixedIndicatorRun.revision_id == revision_id,
            FixedIndicatorRun.timeframe == frame,
            FixedIndicatorRun.target_end <= at,
            FixedIndicatorRun.status == "pending",
        )
        .order_by(FixedIndicatorRun.target_end, FixedIndicatorRun.input_revision)
        .limit(1)
    ).first()
    return row[0] if row else None


def release(db, queue, at):
    """Retire markers in their own transaction, never roll cleanup back on capacity."""
    from sqlalchemy import exists, tuple_

    from ..indicator_demands import try_guard
    from ..storage import IndicatorDemand

    active = {(rid, frame) for _, rid, frame in queue}
    match = tuple_(FixedIndicatorRun.revision_id, FixedIndicatorRun.timeframe).in_(active)
    query = (
        select(Preference, FixedIndicatorRun)
        .outerjoin(FixedIndicatorRun, Preference.key == "oms.atr." + FixedIndicatorRun.id)
        .where(
            Preference.key.startswith("oms.atr."),
            (FixedIndicatorRun.id.is_(None))
            | (FixedIndicatorRun.status != "pending")
            | (
                ~match
                & (FixedIndicatorRun.lease_until <= at)
                & ~exists(
                    select(IndicatorDemand.id).where(
                        IndicatorDemand.run_id == FixedIndicatorRun.id,
                        IndicatorDemand.expires > at,
                        IndicatorDemand.released.is_(False),
                    )
                )
            ),
        )
        .limit(16)
    )
    if not try_guard(db):
        return
    for marker, job in db.execute(query):
        if job and job.status == "pending":
            locked = db.scalar(
                select(FixedIndicatorRun)
                .where(FixedIndicatorRun.id == job.id, FixedIndicatorRun.lease_until <= at)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
            if not locked:
                continue
            if locked.status == "pending" and marker.value.get("reserved"):
                locked.status = "standby"
                locked.lease_token = None
        db.delete(marker)


def advance(revision_id, frame, at):
    errors = []
    # Replay ordered history in bounded slices, yielding to other dependencies.
    deadline = time.monotonic() + 0.5
    for _ in range(16):
        if not composite_aggregates.aggregate_tick(revision_id, frame, on_error=errors.append):
            break
        if errors:
            raise RuntimeError(errors[0])
        if time.monotonic() >= deadline:
            return "aggregate"
    else:
        return "aggregate"
    with transaction() as db:
        task = db.get(CompositeAggregateTask, (revision_id, frame))
        prep = db.get(CompositePreparation, revision_id)
        if (
            not task
            or not prep
            or prep.state.get("revision_frozen")
            or task.applied_input_revision != prep.input_revision
        ):
            return "waiting"
        revision = db.get(CompositeRevision, revision_id)
        page = dict(
            revision_id=revision_id,
            history_version_id=revision.history_version_id,
            input_revision=prep.input_revision,
            timeframe=frame,
        )
        job = requested(db, revision_id, frame, at) or fixed_indicators.request(
            db,
            page,
            {"name": "ATR", "params": {"period": 14}},
            stamp=at,
            input_policy=OBSERVED,
            trading=True,
        )
        if job.status == "complete":
            return "ready"
        enqueue(db, job)
        ident = job.id
    worked = fixed_indicators.indicator_tick(ident, trading=True, raise_errors=True)
    return "indicator" if worked else "waiting"


def run(stop, wake):
    last = None
    review = cleanup = 0
    busy = 0
    with dedicated_connection():
        while not stop.is_set():
            delay = 1
            try:
                if settings.oms_demo_baselines and now_ms() >= review:
                    review = now_ms() + 60000
                    from .market_setup import maintain

                    with transaction() as db:
                        maintain(db, settings.oms_demo_baselines, now_ms())
                with transaction() as db:
                    queue = targets(db, settings.oms_compute_pairs)
                if now_ms() >= cleanup:
                    cleanup = now_ms() + 5000
                    with transaction() as db:
                        release(db, queue, now_ms())
                phase = "idle"
                if queue:
                    last = next((key for key in queue if last is None or key > last), queue[0])
                    phase = advance(*last[1:], now_ms())
                    if phase in ("aggregate", "indicator"):
                        busy = len(queue)
                    if busy:
                        busy -= 1
                        delay = 0.05
                runtime_health.progress(watermark={"dependencies": len(queue), "phase": phase})
            except runtime_health.RuntimeOwnershipLost:
                raise
            except Exception as exc:
                logging.getLogger(__name__).warning("OMS compute deferred: %s", type(exc).__name__)
                runtime_health.progress(state="failed", error=type(exc).__name__)
                delay = 2
            if not stop.wait(0.05):
                wake.wait(delay)
                wake.clear()


def status(db, dataset_id):
    """Aggregate Demo dependencies without disclosing account or plan identifiers."""
    if not settings.oms_compute_pairs:
        return None
    from ..calendar_profile import session_from
    from ..storage import HistoryVersion, Instrument

    versions = set()
    periods = set()
    backlog = 0
    confirmed = []
    dates = []
    for _, rid, frame in targets(db, settings.oms_compute_pairs):
        revision = db.get(CompositeRevision, rid)
        history = db.get(HistoryVersion, revision.history_version_id)
        if history.dataset_id != dataset_id:
            continue
        mapping = db.get(RealtimeMapping, revision.mapping_id)
        target = db.get(MarketDataset, mapping.target_dataset_id)
        prep = db.get(CompositePreparation, rid)
        if (rid, frame) in versions:
            continue
        versions.add((rid, frame))
        periods.add(frame)
        task = db.get(CompositeAggregateTask, (rid, frame))
        if not prep or not task or task.error or task.applied_input_revision < prep.input_revision:
            backlog += 1
        confirmed.append(prep.confirmed_end if prep else 0)
        for profile in (
            history.manifest.get("calendar_profile"),
            db.get(Instrument, target.instrument_id).calendar_profile,
        ):
            session = session_from(profile)
            dates.append(int(session.reviewed_end.timestamp() * 1000) if session else 0)
    if not versions:
        return None
    return dict(
        frames=sorted(periods, key=("H1", "H4", "D1").index),
        waiting=backlog,
        confirmed_end=min(confirmed) or None,
        reviewed_until=min(dates) or None,
    )
