import pytest
from alerts import indicator_demands
from alerts.storage import FixedIndicatorRun
from alerts.trading.market_compute import advance
from sqlalchemy import select
from test_composite_chart import populated


@pytest.mark.parametrize("frame", ["H1", "H4", "D1"])
def test_trade_compute_without_market_runtime(database, monkeypatch, frame):
    _, revision, seam = populated(database, monkeypatch)
    monkeypatch.setattr(indicator_demands, "MAX_PENDING_RUNS", 0)
    for _ in range(12):
        phase = advance(revision, frame, seam + 86400000)
        if phase == "ready":
            break
    assert phase == "ready"
    with database.begin() as db:
        job = db.scalars(select(FixedIndicatorRun)).one()
        assert job.status == "complete" and job.revision_id == revision
        assert job.spec["name"] == "ATR" and job.timeframe == frame


def test_historical_close_progresses_before_latest(database, monkeypatch):
    from alerts import fixed_indicators
    from alerts.observed_indicators import OBSERVED
    from alerts.storage import CompositePreparation, CompositeRevision
    from alerts.trading.market_compute import enqueue

    _, rev, seam = populated(database, monkeypatch)
    with database.begin() as db:
        page = dict(
            revision_id=rev,
            history_version_id=db.get(CompositeRevision, rev).history_version_id,
            input_revision=db.get(CompositePreparation, rev).input_revision,
            timeframe="H1",
        )
        job = fixed_indicators.request(
            db,
            page,
            {"name": "ATR", "params": {"period": 14}},
            stamp=seam,
            input_policy=OBSERVED,
            trading=True,
        )
        enqueue(db, job)
    for _ in range(12):
        advance(rev, "H1", seam + 86400000)
        with database.begin() as db:
            if db.get(FixedIndicatorRun, job.id).status == "complete":
                return
    pytest.fail("pending prior close was starved")


def test_release_and_resume_reserved_run(database, monkeypatch):
    from alerts import fixed_indicators
    from alerts.observed_indicators import OBSERVED
    from alerts.storage import CompositePreparation, CompositeRevision
    from alerts.trading.market_compute import release, requested

    _, rev, seam = populated(database, monkeypatch)
    with database.begin() as db:
        page = dict(
            revision_id=rev,
            history_version_id=db.get(CompositeRevision, rev).history_version_id,
            input_revision=db.get(CompositePreparation, rev).input_revision,
            timeframe="H1",
        )

        def job(at):
            return fixed_indicators.request(
                db,
                page,
                {"name": "ATR", "params": {"period": 14}},
                stamp=at,
                input_policy=OBSERVED,
                trading=True,
            )

        first = job(seam)
        later = job(seam + 86400000)
        assert first.id != later.id
        first.status = "complete"
        db.flush()
        assert requested(db, rev, "H1", seam + 86400000).id == later.id
        release(db, [], seam + 86400000)
        db.flush()
        assert later.status == "standby"
        resumed = job(seam + 86400000)
        assert resumed.id == later.id and resumed.status == "pending"


def test_offline_h4_d1_full_origin_atr_and_recovery(database, monkeypatch):
    from alerts import mt4_continuation
    from alerts.history_artifacts import artifact_tick
    from alerts.history_versions import create_version, import_page
    from alerts.storage import CompositeAggregateTask, CompositeRevision, MarketDataset
    from alerts.trading import models as m
    from alerts.trading.btc_feed import save_minutes
    from alerts.trading.inputs import candle_capture_bar
    from alerts.trading.market_compute import targets
    from alerts.trading.schemas import CandleCapture
    from test_composite_definitions import prepare
    from test_history_versions import Adapter
    from test_market_contracts import batch, identity, minute

    prepare(database, monkeypatch)
    hour = 3600000
    end = 26 * 24 * hour
    with database.begin() as db:
        version = create_version(db, identity().key, 0, end)
    # Observed ATR uses real OHLC observations, independently of trading quality.
    # A sparse synthetic seed must not be treated as a quality/admission proof.
    prices = tuple(minute(i) for i in range(0, end, 4 * hour)) + (minute(end - 60000),)
    adapter = Adapter([batch(window_end=end, observed_at=end, checkpoint=end, rows=prices)])
    while import_page(adapter, version_id=version):
        pass
    while artifact_tick(version):
        pass
    with database.begin() as db:
        acct = m.Account(
            identity=dict(environment="demo", broker="Dukascopy", server="demo"),
            enabled=True,
            token_hash="demo",
            generation=1,
            sequence=1,
            snapshot=dict(
                broker_online=True,
                ea_online=True,
                instruments=[dict(symbol="EURUSD", tick_size="0.00001")],
                quotes={"EURUSD": dict(bid="1.11000", ask="1.11010", observed_at=end)},
            ),
        )
        db.add(acct)
        db.flush()
        head = mt4_continuation.register(db, db.get(MarketDataset, identity().key), acct)
        rev = db.get(CompositeRevision, head.active_revision_id)
        seam = rev.seam
        bindings = [
            CandleCapture(
                composite_id=head.id,
                revision_id=rev.id,
                calendar="ny17",
                timeframe=frame,
                max_chase_atr="0.1",
            )
            for frame in ("H4", "D1")
        ]
        plan = m.Plan(account_id=acct.id, version=1, approved_version=1, state="active")
        db.add(plan)
        db.flush()
        db.add(
            m.Revision(
                plan_id=plan.id,
                account_id=acct.id,
                version=1,
                digest="test",
                spec={
                    "steps": [
                        dict(id=b.timeframe, condition={"capture": b.model_dump()})
                        for b in bindings
                    ]
                },
            )
        )
        db.flush()
        assert len(targets(db, {f"{acct.id}:EURUSD"})) == 2
        assert not targets(db, {"other:EURUSD"})
    while artifact_tick(version):
        pass
    for n, binding in ((4, bindings[0]), (24, bindings[1])):
        at = seam + n * hour + 1000
        monkeypatch.setattr(mt4_continuation, "now_ms", lambda: at)
        with database.begin() as db:
            a = db.get(m.Account, acct.id)
            a.snapshot = {
                **a.snapshot,
                "captured_at": at,
                "quotes": {"EURUSD": dict(bid="1.11000", ask="1.11010", observed_at=at)},
            }
            save_minutes(
                db,
                a.id,
                [[t, "1.10", "1.12", "1.09", "1.11"] for t in range(seam, at - 1000, 60000)],
                at,
                "EURUSD",
            )
            db.flush()
            mt4_continuation.publish_all(db)
        for _ in range(30):
            if advance(rev.id, binding.timeframe, at) == "ready":
                break
        else:
            pytest.fail("offline ATR never completed")
        with database.begin() as db:
            bar = candle_capture_bar(db, binding, seam, at=at)
            assert bar["bar"]["observed_minutes"] == n * 60
            assert float(bar["atr"]) == pytest.approx(0.03)
            assert (
                db.get(CompositeAggregateTask, (rev.id, binding.timeframe)).applied_input_revision
                == bar["input_revision"]
            )


def test_aggregate_catchup_yields_to_other_frames(monkeypatch):
    from alerts.trading import market_compute

    calls = []
    monkeypatch.setattr(market_compute.composite_aggregates, "aggregate_tick",
                        lambda *args, **kwargs: not calls.append(args))
    assert advance("source", "H1", 1) == "aggregate"
    assert calls == [("source", "H1")] * 16
