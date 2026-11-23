"""A retried empty historical window must not hold current confirmations hostage."""

import os

import pytest
from alerts import live_pricing as live
from alerts.live_confirmation import health
from alerts.market_contracts import RequestResult
from alerts.storage import LiveMinute, LiveState
from sqlalchemy import select
from test_live_pricing import candles, quote
from test_live_pricing import running as _running
from test_market_contracts import minute
from test_provider_postgres import provider_pg as provider_pg


@pytest.fixture(params=["sqlite", "postgres"])
def running(request, monkeypatch):
    if request.param == "postgres":
        if not os.getenv("TEST_POSTGRES_URL"):
            pytest.skip("Requires isolated PostgreSQL")
        factory, _ = request.getfixturevalue("provider_pg")
    else:
        factory = request.getfixturevalue("database")
    return _running.__wrapped__(factory, monkeypatch)


def test_empty_retry_advances_without_claiming_closure_then_current_data_recovers(running):
    factory, owner, epoch, identities = running
    identity = identities["EUR_USD"]
    old = dict(window_start=0, window_end=60000, rows=())
    live.commit_confirmation(owner, epoch, candles(identity, **old,
        checkpoint=0, result=RequestResult(status="unavailable")), now=125000)
    live.commit_confirmation(owner, epoch, candles(identity, **old,
        checkpoint=60000, result=RequestResult(status="empty_success")), now=126000)
    with factory() as db:
        state = db.get(LiveState, identity.key)
        assert not state.ready and health(db, state)["open"]
        unknown = db.scalar(select(LiveMinute).where(
            LiveMinute.dataset_id == identity.key, LiveMinute.start == 0))
        assert unknown.expected is None and unknown.confirmed_at is None
    assert live.renew(owner, now=150000)
    assert live.renew(owner, now=175000)
    assert live.confirmation_window(owner, epoch, identity, now=195000) == (60000, 180000)
    live.commit_confirmation(owner, epoch, candles(identity, window_start=60000,
        window_end=180000, rows=(minute(120000, volume="4"),), checkpoint=180000), now=195000)
    with factory() as db:
        state = db.get(LiveState, identity.key)
        assert state.ready and state.confirmed_end == 180000
        assert not health(db, state)["open"]


def test_observed_missing_minute_still_blocks_recovery(running):
    factory, owner, epoch, identities = running
    identity = identities["EUR_USD"]
    live.publish_event(owner, epoch, quote(identity, epoch, source=1000), identities, now=125000)
    old = dict(window_start=0, window_end=60000, rows=())
    live.commit_confirmation(owner, epoch, candles(identity, **old,
        checkpoint=0, result=RequestResult(status="timeout")), now=125000)
    live.commit_confirmation(owner, epoch, candles(identity, **old,
        checkpoint=60000, result=RequestResult(status="empty_success")), now=126000)
    assert live.confirmation_window(owner, epoch, identity, now=150000) == (0, 120000)
    with factory() as db:
        state = db.get(LiveState, identity.key)
        assert not state.ready and health(db, state)["open"]


def test_successive_empty_pages_keep_query_progress_and_health_bounds(running, monkeypatch):
    factory, owner, epoch, identities = running
    identity = identities["EUR_USD"]
    monkeypatch.setattr(live.settings, "oanda_stream_lease_seconds", 600)
    assert live.renew(owner, now=125000)
    live.commit_confirmation(owner, epoch, candles(identity, rows=(), checkpoint=0,
        result=RequestResult(status="timeout")), now=125000)
    for start, end in ((0, 120000), (120000, 360000)):
        live.commit_confirmation(owner, epoch, candles(identity, window_start=start,
            window_end=end, rows=(), checkpoint=end,
            result=RequestResult(status="empty_success")), now=425000)
        with factory() as db:
            state = db.get(LiveState, identity.key)
            value = health(db, state)
            assert value["open"] and not state.ready
            assert value["window_start"] == end <= value["window_end"]
    assert live.confirmation_window(owner, epoch, identity, now=495000) == (360000, 480000)
