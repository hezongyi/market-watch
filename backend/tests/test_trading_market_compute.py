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
