"""Persisted periods preserve fixed inputs, corrections, seam and recovery."""

import pytest
from alerts import composite_aggregates as cache
from alerts.chart_data import FRAMES
from alerts.composite_chart import chart_page
from alerts.composite_series import period, read_window
from alerts.storage import (
    CompositeAggregateBar,
    CompositeAggregateTask,
    CompositeInputEvent,
    CompositeRevision,
)
from sqlalchemy import func, select
from test_composite_chart import populated
from test_fixed_series_revisions import correction


def drain(revision, frame):
    for _ in range(100):
        if not cache.aggregate_tick(revision, frame):
            return
    raise AssertionError("Period task did not finish")


def test_persisted_pages_match_stitched_inputs_and_skip_m1_reads(database, monkeypatch):
    composite, revision, seam = populated(database, monkeypatch)
    expected = {}
    with database.begin() as db:
        for frame in FRAMES:
            expected[frame] = chart_page(db, composite, frame, count=20, now=200010000)["bars"]
    for frame in FRAMES:
        drain(revision, frame)
    def forbidden(*args, **kwargs):
        raise AssertionError("Completed period cache must not reconstruct M1")
    monkeypatch.setattr("alerts.composite_chart.read_window", forbidden)
    with database.begin() as db:
        for frame in FRAMES:
            page = chart_page(db, composite, frame, count=20, now=200010000)
            assert page["bars"] == expected[frame]
            assert page["materialized"] and page["bounded_partitions"] == 0
        assert db.scalar(select(func.count()).select_from(CompositeAggregateTask)) == 9


def test_accepted_correction_invalidates_only_affected_buckets_and_old_inputs_remain(database, monkeypatch):
    composite, revision, seam = populated(database, monkeypatch)
    drain(revision, "M1")
    with database.begin() as db:
        old = chart_page(db, composite, "M1", count=20, input_revision=1, now=200010000)
        correction(db, revision, seam + 60000, 200001000, "1.115")
    with database.begin() as db:
        assert not chart_page(db, composite, "M1", count=20, now=200010000)["materialized"]
        assert chart_page(db, composite, "M1", count=20, input_revision=1, now=200010000)["bars"] == old["bars"]
    drain(revision, "M1")
    with database.begin() as db:
        page = chart_page(db, composite, "M1", count=20, now=200010000)
        assert page["materialized"] and page["input_revision"] == 2
        assert next(b for b in page["bars"] if b["start"] == seam + 60000)["close"] == "1.115"
        assert db.scalar(select(func.count()).select_from(CompositeAggregateBar).where(
            CompositeAggregateBar.input_revision == 2)) == 1
        assert chart_page(db, composite, "M1", count=20, input_revision=1, now=200010000)["bars"] == old["bars"]
    with pytest.raises(ValueError, match="immutable"):
        with database.begin() as db:
            db.scalar(select(CompositeAggregateBar)).data = {"changed": True}
            db.flush()


def test_expired_owner_cannot_publish_after_successor_and_next_event_arrival_is_preserved(database, monkeypatch):
    composite, revision, seam = populated(database, monkeypatch)
    old = cache.claim(revision, "M1")
    old_bars = cache.build(old)
    with database.begin() as db:
        db.get(CompositeAggregateTask, (revision, "M1")).lease_until = 0
    successor = cache.claim(revision, "M1")
    assert successor["token"] != old["token"]
    with pytest.raises(TimeoutError, match="superseded"):
        cache.commit(old, old_bars)
    with database.begin() as db:
        correction(db, revision, seam + 600000, 200001000)
    cache.commit(successor, cache.build(successor))
    drain(revision, "M1")
    with database.begin() as db:
        task = db.get(CompositeAggregateTask, (revision, "M1"))
        assert task.applied_input_revision == 2 and task.offset == 0
        assert chart_page(db, composite, "M1", now=200010000)["bars"][-1]["start"] == seam + 600000


def test_partial_event_checkpoint_does_not_publish_stale_page(database, monkeypatch):
    composite, revision, seam = populated(database, monkeypatch)
    monkeypatch.setattr(cache, "MAX_BUCKETS", 2)
    cache.aggregate_tick(revision, "M1")  # Version zero seam seed.
    cache.aggregate_tick(revision, "M1")
    with database.begin() as db:
        task = db.get(CompositeAggregateTask, (revision, "M1"))
        assert task.applied_input_revision == 0 and task.offset == 2
        assert not chart_page(db, composite, "M1", now=200010000)["materialized"]
    drain(revision, "M1")
    with database.begin() as db:
        assert chart_page(db, composite, "M1", now=200010000)["materialized"]
        assert db.get(CompositeAggregateTask, (revision, "M1")).offset == 0


@pytest.mark.parametrize("frame", ["H4", "D1"])
def test_retained_plan_only_can_read_confirmed_tail_after_31_days(database, monkeypatch, frame):
    from alerts import fixed_indicators, live_window
    from alerts.observed_indicators import OBSERVED
    from alerts.storage import FixedIndicatorRun
    from alerts.trading import models as m
    from test_fixed_indicators import add_tail
    from test_fixed_indicators import drain as calculate
    from test_market_contracts import minute

    composite, revision, seam = populated(database, monkeypatch)
    for day in range(1, 31):
        stamp = seam + day * 86400000
        add_tail(database, revision, [minute(stamp, volume="3", close="1.115")], observed_at=stamp + 60000)
    drain(revision, frame)
    at = seam + 31 * 86400000
    monkeypatch.setattr(live_window, "now_ms", lambda: at)
    with database.begin() as db:
        db.add(m.Account(id="fixture", identity={}, token_hash="fixture"))
        db.flush()
        plan = m.Plan(id="retained", account_id="fixture", version=1, approved_version=1, state="active")
        db.add(plan)
        db.flush()
        binding = dict(revision_id=revision, composite_id=composite, timeframe=frame)
        db.add(m.Revision(plan_id=plan.id, account_id=plan.account_id, version=1, digest="unchanged",
                          spec={"steps": [{"condition": {"capture": binding}}]}))
        db.flush()
        assert not chart_page(db, composite, frame, now=at)["materialized"]
        page = chart_page(db, composite, frame, now=at, revision_id=revision, retained=True)
        assert page["materialized"] and any(b["end"] > seam for b in page["bars"])
        run = fixed_indicators.request(db, page, {"name": "ATR", "params": {"period": 14}},
                                       stamp=at, input_policy=OBSERVED)
        run_id = run.id
    calculate(run_id)
    with database.begin() as db:
        run = db.get(FixedIndicatorRun, run_id)
        assert run.status == "complete", run.error
        values = fixed_indicators.outputs(db, run, seam, at)
        assert values[-1]["start"] == period(stamp, frame, "ny17")[0]
        assert db.get(m.Revision, ("retained", 1)).digest == "unchanged"
        assert values[-1]["initialized"] and float(values[-1]["values"]["value"]) > 0
        plan = db.get(m.Plan, "retained")
        plan.state = "archived"
        db.flush()
        with pytest.raises(ValueError, match="retained"):
            chart_page(db, composite, frame, now=at, revision_id=revision, retained=True)


def test_expired_persisted_buckets_are_not_served_and_pages_stay_exclusive(database, monkeypatch):
    composite, revision, seam = populated(database, monkeypatch)
    times = [seam + day * 86400000 for day in (50, 100, 150)]
    with database.begin() as db:
        for i, at in enumerate(times):
            correction(db, revision, at, at + 100000 + i)
    drain(revision, "MN")
    with database.begin() as db:
        seen, before = [], None
        for _ in range(10):
            page = chart_page(db, composite, "MN", before=before, count=1, now=times[-1] + 100000)
            assert not page["materialized"] and page["bounded_partitions"] <= 4
            seen += [bar["start"] for bar in page["bars"]]
            before = page["next_before"]
            if before is None:
                break
        from alerts.composite_series import period

        expected = {period(at, "MN", "ny17")[0] for at in (0, times[-1])}
        assert len(seen) == len(set(seen)) == 2 and set(seen) == expected


def test_bucket_time_closure_updates_without_new_input_and_pending_seam_is_retained(database, monkeypatch):
    composite, revision, seam = populated(database, monkeypatch)
    drain(revision, "M5")
    with database.begin() as db:
        early = chart_page(db, composite, "M5", count=2, now=seam + 330000)["bars"][-1]
        late = chart_page(db, composite, "M5", count=2, now=seam + 900000)["bars"][-1]
        assert not early["time_closed"] and late["time_closed"]
        assert early["source_confirmed"] == late["source_confirmed"]
        r = db.get(CompositeRevision, revision)
        check = read_window(db, composite, "M5", seam, seam + 600000, input_revision=1, now=seam + 900000)
        assert late == check["bars"][-1] and r.seam == seam


def test_failed_build_keeps_checkpoint_and_retry_recovers(database, monkeypatch):
    _, revision, _ = populated(database, monkeypatch)
    original = cache.build
    monkeypatch.setattr(cache, "build", lambda _: (_ for _ in ()).throw(RuntimeError("temporary failure")))
    errors = []
    assert cache.aggregate_tick(revision, "H4", on_error=errors.append)
    assert errors == ["RuntimeError"]
    with database.begin() as db:
        task = db.get(CompositeAggregateTask, (revision, "H4"))
        assert task.applied_input_revision == -1 and task.offset == 0
        assert task.error == "RuntimeError" and task.attempts == 1 and not task.lease_token
        task.next_at = 0
    monkeypatch.setattr(cache, "build", original)
    drain(revision, "H4")
    with database.begin() as db:
        task = db.get(CompositeAggregateTask, (revision, "H4"))
        assert task.applied_input_revision == 1 and task.error is None and task.attempts == 0


def test_materialized_page_overlays_only_valid_provisional_stream_and_never_persists_it(database, monkeypatch):
    from alerts import live_pricing as live
    from alerts.market_contracts import DatasetIdentity, QuoteEvent
    from alerts.storage import MarketDataset, PricingOwner, RealtimeMapping

    composite, revision_id, _ = populated(database, monkeypatch)
    drain(revision_id, "M1")
    with database.begin() as db:
        revision = db.get(CompositeRevision, revision_id)
        target = db.get(MarketDataset, db.get(RealtimeMapping, revision.mapping_id).target_dataset_id)
        ident = DatasetIdentity.model_validate(target.identity)
        count = db.scalar(select(func.count()).select_from(CompositeAggregateBar))
    owner = live.claim(live.settings.oanda_account_id, now=200010000)
    epoch = live.begin_connection(owner, {"EUR_USD": ident}, now=200010000)
    live.publish_event(owner, epoch, QuoteEvent(identity=ident, bid="1.10", ask="1.11",
        source_time=200005000, received_at=200006000, tradeable=True, connection_epoch=epoch, sequence=1),
        {"EUR_USD": ident}, now=200010000)
    with database.begin() as db:
        confirmed = chart_page(db, composite, "M1", count=3, input_revision=1, now=200010000)
        sampled = chart_page(db, composite, "M1", count=3, provisional=True, now=200010000)
        assert confirmed["materialized"] and sampled["materialized"]
        assert not sampled["bars"][-1]["source_confirmed"]
        assert sampled["bars"][-1]["start"] > confirmed["bars"][-1]["start"]
        assert sampled["bars"][-1]["segments"][0]["provisional_minutes"]
        assert db.scalar(select(func.count()).select_from(CompositeAggregateBar)) == count
        db.get(PricingOwner, owner[0]).expires = 0
    with database.begin() as db:
        expired = chart_page(db, composite, "M1", count=3, provisional=True, now=200010000)
        assert expired["bars"] == sampled["bars"], 'accepted display prices survive owner expiry'


def two_minute_input(database, revision_id, at, observed):
    """One input revision whose event spans two M1 buckets."""
    from alerts.composite_inputs import apply_minutes
    from alerts.confirmed_minutes import record
    from alerts.market_contracts import DatasetIdentity
    from alerts.storage import MarketDataset, RealtimeMapping
    from test_market_contracts import batch, minute

    with database.begin() as db:
        revision = db.get(CompositeRevision, revision_id)
        target = db.get(MarketDataset, db.get(RealtimeMapping, revision.mapping_id).target_dataset_id)
        apply_minutes(db, record(db, batch(identity=DatasetIdentity.model_validate(target.identity),
            window_start=at, window_end=at + 120000, checkpoint=at + 120000, observed_at=observed,
            volume_kind="price_count", volume_unit="quotes", rows=(
                minute(at, close="1.11", volume="3"), minute(at + 60000, close="1.12", volume="3")))))


def test_only_the_commit_that_advances_the_waterline_wakes_alert_rules(database, monkeypatch):
    from alerts import publication_wakeup

    composite, revision, seam = populated(database, monkeypatch)
    drain(revision, 'M1')
    with database() as db:
        latest = max(m['start'] for e in db.scalars(select(CompositeInputEvent).where(
            CompositeInputEvent.revision_id == revision)) for m in e.input_manifest['minutes'])
    two_minute_input(database, revision, latest + 60000, 200002000)
    monkeypatch.setattr(cache, 'MAX_BUCKETS', 1)
    notified = []
    monkeypatch.setattr(publication_wakeup, 'notify', notified.append)
    first = cache.claim(revision, 'M1')
    assert first['total'] == 2, 'The chunked path is what this case exercises'
    cache.commit(first, cache.build(first))
    with database() as db:
        assert db.get(CompositeAggregateTask, (revision, 'M1')).applied_input_revision == (
            first['input_revision'] - 1)
    # An unfinished chunk leaves applied_input_revision where it was, so rules
    # still cannot judge this input and no hint is delivered.
    assert notified == []
    drain(revision, 'M1')
    # The commit that moves the waterline is the one that wakes alert rules.
    assert len(notified) == 1


@pytest.mark.parametrize('frame', ['M1', 'M5'])
@pytest.mark.parametrize('mode', ['ordinary', 'cold', 'warm'])
@pytest.mark.parametrize('count', [3, 30])
def test_materialized_display_batches_contiguous_pending_buckets(database, monkeypatch, frame, mode, count):
    from alerts import composite_chart, composite_series
    from alerts import live_pricing as live
    from alerts.composite_realtime import CurrentBuckets
    from alerts.display_snapshots import capture
    from alerts.market_contracts import DatasetIdentity, QuoteEvent
    from alerts.storage import MarketDataset, RealtimeMapping

    composite, revision_id, _ = populated(database, monkeypatch)
    drain(revision_id, frame)
    with database.begin() as db:
        revision = db.get(CompositeRevision, revision_id)
        target = db.get(MarketDataset, db.get(RealtimeMapping, revision.mapping_id).target_dataset_id)
        ident = DatasetIdentity.model_validate(target.identity)
    start, now = 200005000, 200005000 + 11 * 60000
    owner = live.claim(live.settings.oanda_account_id, now=start)
    epoch = live.begin_connection(owner, {'EUR_USD': ident}, now=start)
    with database.begin() as db:
        db.get(live.PricingOwner, owner[0]).expires = now + 60000
    for i in range(12):
        at = start + i * 60000
        live.publish_event(owner, epoch, QuoteEvent(identity=ident, bid=str(1.1 + i / 10000),
            ask='1.12', source_time=at, received_at=at, tradeable=True,
            connection_epoch=epoch, sequence=i+1), {'EUR_USD': ident}, now=at)
    with database.begin() as db:
        snapshot = capture(db, db.get(CompositeRevision, revision_id), frame, now)
        assert len(snapshot.content['observations']) == 12
        left = period(start, frame, 'ny17')[0]
        right = period(now, frame, 'ny17')[1]
        expected = read_window(db, composite, frame, left, right,
            revision_id=revision_id, provisional=True, now=now, display_snapshot=snapshot)['bars']
        worker = None if mode == 'ordinary' else CurrentBuckets()
        if mode == 'warm':
            chart_page(db, composite, frame, count=count, provisional=True,
                       now=now, display_snapshot=snapshot, realtime=worker)
        calls = []
        original = composite_chart.read_window
        def measured(*args, **kwargs):
            calls.append((args[3], args[4]))
            return original(*args, **kwargs)
        monkeypatch.setattr(composite_chart, 'read_window', measured)
        monkeypatch.setattr(composite_series, 'read_window', measured)
        page = chart_page(db, composite, frame, count=count, provisional=True,
                          now=now, display_snapshot=snapshot, realtime=worker)
        assert page['materialized']
        assert [bar for bar in page['bars'] if bar['start'] >= left] == expected[-count:]
        assert calls == [(expected[-(min(count + 1, len(expected)))]['start'], right)], (
            'Read only visible pending buckets in one bounded range')


def test_warm_display_snapshot_never_adopts_later_confirmed_prices(database, monkeypatch):
    from alerts.composite_realtime import CurrentBuckets
    from alerts.display_snapshots import capture

    composite, revision_id, seam = populated(database, monkeypatch)
    worker = CurrentBuckets()
    with database.begin() as db:
        chart_page(db, composite, 'M1', count=20, provisional=True, now=200010000, realtime=worker)
    with database.begin() as db:
        correction(db, revision_id, seam + 60000, 200001000, '1.115')
    with database.begin() as db:
        snapshot = capture(db, db.get(CompositeRevision, revision_id), 'M1', 200010000)
        assert snapshot.input_revision == 2
    with database.begin() as db:
        correction(db, revision_id, seam + 60000, 200002000, '1.116')
    with database.begin() as db:
        expected = chart_page(db, composite, 'M1', count=20, provisional=True,
            now=200010000, display_snapshot=snapshot)
        actual = chart_page(db, composite, 'M1', count=20, provisional=True,
            now=200010000, display_snapshot=snapshot, realtime=worker)
        assert actual['input_revision'] == 2
        assert actual['bars'] == expected['bars'], 'Later confirmations cannot leak into an older display credential'
