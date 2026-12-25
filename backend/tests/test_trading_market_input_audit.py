from types import SimpleNamespace

import pytest
from alerts import mt4_continuation
from alerts.storage import CompositeInputEvent, CompositeRevision, MarketDataset
from alerts.trading.btc_feed import save_minutes
from alerts.trading.models import Account
from sqlalchemy import select
from test_composite_preparation import ready
from test_market_contracts import identity

from scripts.audit_oms_market_inputs import audit, cutoff, run


@pytest.mark.parametrize("value", ["2026-12-25", "2026-12-25T01:01", "1950-01-01T00:00Z"])
def test_no_implicit_clock(value):
    with pytest.raises(ValueError):
        cutoff(value)


def test_never_query_live():
    with pytest.raises(ValueError):
        run(SimpleNamespace(environment="live"))


def test_pinned_demo(database, monkeypatch):
    from alerts.storage import now_ms
    from sqlalchemy import event

    # ready() uses a 1970 market clock while SQL creation timestamps use wall time.
    monkeypatch.setattr("alerts.live_window.lower_bound", lambda now=None: 0)
    other = ready(database, monkeypatch)
    with database.begin() as db:
        start = db.get(CompositeRevision, other).seam
        at = start + 61000
        monkeypatch.setattr(mt4_continuation, "now_ms", lambda: at)
        account = Account(
            identity=dict(environment="demo", broker="Dukascopy", server="demo"),
            enabled=True,
            token_hash="demo",
            generation=1,
            sequence=2,
            snapshot=dict(
                captured_at=at,
                broker_online=True,
                ea_online=True,
                instruments=[dict(symbol="EURUSD", tick_size="0.00001")],
                quotes={"EURUSD": dict(bid="1.12345", ask="1.12349", observed_at=at)},
            ),
        )
        db.add(account)
        db.flush()
        c = mt4_continuation.register(db, db.get(MarketDataset, identity().key), account)
        origin = now_ms() + 5000

        @event.listens_for(db, "before_flush")
        def publication_clock(session, *args):
            for row in session.new:
                if isinstance(row, CompositeInputEvent):
                    row.created_at = origin + row.input_revision * 1000

        for i in range(2):
            price = "1.12345"
            save_minutes(
                db,
                account.id,
                [[start + i * 60000, price, price, price, price]],
                at + i * 60000,
                "EURUSD",
            )
            db.flush()
            mt4_continuation.publish_all(db)
            db.flush()
        events = list(
            db.scalars(
                select(CompositeInputEvent)
                .where(CompositeInputEvent.revision_id == c.active_revision_id)
                .order_by(CompositeInputEvent.input_revision)
            )
        )
        assert len(events) == 2
        assert events[0].created_at < events[1].created_at
        db.flush()
        t = events[0].created_at
        monkeypatch.setattr("scripts.audit_oms_market_inputs.now_ms", lambda: t + 60000)
        result = audit(db, account, "EURUSD", ["H1"], t, 30)
        assert result["input_revision"] == 1
        assert result["confirmed_end"] == start + 60000
        assert result == audit(db, account, "EURUSD", ["H1"], t, 30)
        assert not db.dirty and not db.new and not db.deleted
        assert audit(db, account, "EURUSD", ["H1"], t + 60000, 30)["input_revision"] == 2


def test_candidate_never_replaces_existing_binding(database, monkeypatch):
    from alerts.capabilities.context import CapabilityError
    from alerts.storage import RealtimeMapping, SourceMinuteRevision
    from alerts.trading.market_binding import candidates, choose
    from alerts.trading.service import check_terminal

    from scripts.shadow_oms_candle_quality import december_profile

    other = ready(database, monkeypatch)
    with database.begin() as db:
        start = db.get(CompositeRevision, other).seam
        at = start + 61000
        monkeypatch.setattr(mt4_continuation, "now_ms", lambda: at)
        account = Account(
            identity=dict(environment="demo", broker="Dukascopy", server="demo"),
            enabled=True,
            token_hash="demo",
            generation=1,
            sequence=2,
            snapshot=dict(
                captured_at=at,
                broker_online=True,
                ea_online=True,
                instruments=[dict(symbol="EURUSD", tick_size="0.00001")],
                quotes={"EURUSD": dict(bid="1.12345", ask="1.12349", observed_at=at)},
            ),
        )
        db.add(account)
        db.flush()
        dataset = db.get(MarketDataset, identity().key)
        old = mt4_continuation.register(db, dataset, account)
        target = mt4_continuation.identity_for(account.id, account.identity, "EURUSD")
        profile = december_profile(target.model_dump(), "EURUSD")
        new = mt4_continuation.register(db, dataset, account, profile=profile)
        assert old.id != new.id
        save_minutes(db, account.id, [[start, *["1.12345"] * 4]], at, "EURUSD")
        db.flush()
        mt4_continuation.publish_all(db)
        db.flush()
        assert len(list(candidates(db, account, "EURUSD"))) == 2
        assert (
            mt4_continuation.sources(db, account)["EURUSD"]["revision_id"] == old.active_revision_id
        )
        with pytest.raises(CapabilityError):
            check_terminal(db, account, db.get(CompositeRevision, new.active_revision_id), "EURUSD")
        with pytest.raises(ValueError, match="history is not available"):
            choose(db, account, "EURUSD", new.active_revision_id, review="test", at=at)
        assert db.get(RealtimeMapping, old.mapping_id).target_dataset_id == target.key
        assert (
            len(
                list(
                    db.scalars(
                        select(SourceMinuteRevision).where(SourceMinuteRevision.start == start)
                    )
                )
            )
            == 1
        )


def test_demo_discovery_is_idempotent_and_never_enables(database, monkeypatch):
    from alerts.trading.market_binding import candidates
    from alerts.trading.market_setup import history_candidate, maintain

    from scripts.shadow_oms_candle_quality import december_profile

    ready(database, monkeypatch)
    with database.begin() as db:
        accounts = []
        for env in ("demo", "live"):
            acct = Account(
                identity={"environment": env, "broker": "Dukascopy", "server": env},
                token_hash=env,
                enabled=False,
                snapshot={
                    "instruments": [dict(symbol="EURUSD", tick_size="0.00001")],
                    "quotes": {"EURUSD": dict(bid="1.1", ask="1.2")},
                },
            )
            db.add(acct)
            accounts.append(acct)
        db.flush()
        dataset = db.get(MarketDataset, identity().key)
        for _ in range(2):
            maintain(db, [dataset.id], 165725000)
            db.flush()
        assert len(list(candidates(db, accounts[0], "EURUSD", ready=False))) == 1
        assert not list(candidates(db, accounts[1], "EURUSD", ready=False))
        assert not any(a.enabled for a in accounts)
        profile = december_profile(dataset.identity, "EURUSD")
        first = history_candidate(db, dataset, profile)
        assert first[0] != dataset.id and history_candidate(db, dataset, profile) == first
        with pytest.raises(ValueError, match="unique supported"):
            maintain(db, [dataset.id, first[0]], 165725000)


@pytest.mark.parametrize("basis", ["price", "trend", "sma20_v1", "capture"])
@pytest.mark.parametrize(
    "close,at,expected", [("2", 11, "hit"), ("1", 11, "no_cross"), ("2", 12, "missed")]
)
def test_decision_comparison(basis, close, at, expected):
    from scripts.replay_oms_decisions import compare

    facts = dict(
        direction="above",
        threshold="1",
        close=close,
        previous="1",
        prior_level="1",
        plan_id="secret",
    )
    payload = dict(close_at=10, checked_at=at, deadline=12, outcome=expected, evidence=facts)
    condition = dict(basis=basis, direction="above")
    result = compare(payload, condition)
    assert result["comparison"] == "match" and "secret" not in str(result)
    payload["outcome"] = "missed" if expected != "missed" else "hit"
    assert compare(payload, condition)["comparison"] == "mismatch"
    del facts["close"]
    assert compare(payload, condition)["comparison"] == "unknown"
    with pytest.raises(ValueError):
        compare(payload, dict(condition, direction="below"))


def test_recorded_expiry_does_not_leak_across_approved_versions(database):
    from alerts.trading.models import Event, Plan, Revision

    from scripts.replay_oms_decisions import replay

    with database.begin() as db:
        db.add(Account(id="demo", identity={"environment": "demo"}, token_hash="demo"))
        db.flush()
        db.add(Plan(id="p", account_id="demo", version=1, approved_version=1, state="expired"))
        db.flush()

        def approved(version):
            db.add(
                Revision(
                    plan_id="p",
                    version=version,
                    account_id="demo",
                    approved_at=version * 10,
                    spec={"steps": []},
                    digest="test",
                )
            )
            db.flush()

        approved(1)
        db.add(
            Event(
                account_id="demo",
                plan_id="p",
                observed_at=12,
                source_key="x",
                kind="plan_expired",
                payload={"ticket": "private"},
            )
        )
        db.flush()
        assert replay(db, "demo", "p", 1) == [{"observed_at": 12, "event": "plan_expired"}]
        with pytest.raises(ValueError):
            replay(db, "other", "p", 1)
        approved(2)
        assert not replay(db, "demo", "p", 1)
        assert not replay(db, "demo", "p", 2)
