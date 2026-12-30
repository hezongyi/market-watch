import pytest
from alerts import managed_continuation, mt4_continuation
from alerts.capabilities.context import CapabilityError
from alerts.composite_chart import chart_page
from alerts.composite_quotes import live_snapshot
from alerts.storage import CompositeMinute, CompositeRevision, MarketDataset
from alerts.trading.btc_feed import save_minutes
from alerts.trading.models import Account
from alerts.trading.service import check_terminal
from test_composite_preparation import ready
from test_market_contracts import identity


def test_terminal_push_account_selection_and_freshness(database, monkeypatch):
    other = ready(database, monkeypatch)
    with database.begin() as db:
        dataset = db.get(MarketDataset, identity().key)
        start = db.get(CompositeRevision, other).seam
        at = start + 61000
        monkeypatch.setattr(mt4_continuation, "now_ms", lambda: at)
        accounts, revisions = [], []
        for env, price in (("demo", "1.12345"), ("live", "1.12346")):
            acct = Account(identity=dict(environment=env, broker="Dukascopy", server=env),
                token_hash=env, generation=1, sequence=2, snapshot=dict(captured_at=at,
                broker_online=True, ea_online=True, instruments=[dict(symbol="EURUSD", tick_size="0.00001")],
                quotes={"EURUSD": dict(bid=price, ask="1.12349", observed_at=at)}))
            db.add(acct)
            db.flush()
            accounts.append(acct)
            c = mt4_continuation.register(db, dataset, acct)
            revisions.append(db.get(CompositeRevision, c.active_revision_id))
            save_minutes(db, acct.id, [[start, price, price, price, price]], at, "EURUSD")
        db.flush()
        mt4_continuation.publish_all(db)
        db.flush()
        for acct, revision in zip(accounts, revisions, strict=True):
            report = managed_continuation.configure(db, dataset.id, value=True, mapping_id=revision.mapping_id)
            assert report["composite"]["live_source"] == "mt4"
            assert report["composite"]["id"] == revision.composite_id
            live = live_snapshot(db, revision, now=at)
            assert live["quote_ready"] and live["confirmed_tail_ready"]
            assert not live_snapshot(db, revision, now=at + 15001)["quote_ready"]
            page = chart_page(db, revision.composite_id, "M1", count=1, now=at)
            assert page["bars"][-1]["close"] == acct.snapshot["quotes"]["EURUSD"]["bid"]
            check_terminal(db, acct, revision, "EURUSD")
        from alerts.series_access import search_page
        items = search_page(db, "EURUSD", kind="composite")["items"]
        assert {"MT4 实盘", "MT4 模拟"} <= {item["live_source_display"] for item in items}
        with pytest.raises(CapabilityError):
            check_terminal(db, accounts[0], revisions[1], "EURUSD")
        managed_continuation.configure(db, dataset.id, value=True,
            mapping_id=db.get(CompositeRevision, other).mapping_id)
        assert mt4_continuation.sources(db, accounts[0])["EURUSD"]["revision_id"] == revisions[0].id

    from alerts import composite_preparation, composite_revisions
    from alerts.storage import CompositePreparation, MarketComposite
    from test_composite_revisions import prepared

    old = revisions[0]
    monkeypatch.setattr(composite_revisions, "now_ms", lambda: start + 66000)
    with database.begin() as db:
        candidate = composite_revisions.create(db, old.composite_id, {
            "request_id": "terminal-rollover", "expected_revision_id": old.id,
            "history_version_id": old.history_version_id, "mapping_id": old.mapping_id,
            "seam": start, "allow_non_day_boundary": True, "reason": "验证终端确认分钟轮换"})
    assert composite_preparation.preparation_tick(None, candidate.id)
    with database.begin() as db:
        prep = db.get(CompositePreparation, candidate.id)
        assert prep.status == "queried" and prep.confirmed_end == start + 60000, prep.error
    prepared(database, candidate.id)
    with database.begin() as db:
        body = {"request_id": "activate-terminal", "expected_revision_id": old.id}
        first = composite_revisions.activate(db, old.composite_id, candidate.id, body)
        assert composite_revisions.activate(db, old.composite_id, candidate.id, body) is first
        assert db.get(MarketComposite, old.composite_id).active_revision_id == candidate.id


def test_late_terminal_m1_backfill_fills_minutes_before_confirmed_tail(database, monkeypatch):
    other = ready(database, monkeypatch)
    with database.begin() as db:
        dataset = db.get(MarketDataset, identity().key)
        revision = db.get(CompositeRevision, other)
        start = revision.seam
        at = start + 21 * 60000
        monkeypatch.setattr(mt4_continuation, "now_ms", lambda: at)
        acct = Account(identity=dict(environment="demo", broker="Dukascopy", server="demo",
            login="1", currency="USD", terminal_id="mt4-demo"), token_hash="demo", generation=1,
            sequence=1, snapshot=dict(captured_at=at, broker_online=True, ea_online=True,
                instruments=[dict(symbol="EURUSD", tick_size="0.00001")],
                quotes={"EURUSD": dict(bid="1.10000", ask="1.10010", observed_at=at)}))
        db.add(acct)
        db.flush()
        composite = mt4_continuation.register(db, dataset, acct)
        live_revision = db.get(CompositeRevision, composite.active_revision_id)

        late = [start + 20 * 60000, "1.10000", "1.10020", "1.09990", "1.10010"]
        save_minutes(db, acct.id, [late], at, "EURUSD")
        mt4_continuation.publish_all(db)
        db.flush()
        assert db.get(CompositeMinute, (live_revision.id, late[0])) is not None
        assert db.get(CompositeMinute, (live_revision.id, start)) is None

        # The terminal backfill later returns older M1 bars while keeping the
        # already confirmed newest bar. Those older rows must reach composites.
        earlier = [
            [start, "1.09980", "1.10000", "1.09970", "1.09990"],
            [start + 60000, "1.09990", "1.10010", "1.09980", "1.10000"],
        ]
        next_at = at + 60000
        monkeypatch.setattr(mt4_continuation, "now_ms", lambda: next_at)
        acct.snapshot["captured_at"] = next_at
        acct.snapshot["quotes"]["EURUSD"]["observed_at"] = next_at
        save_minutes(db, acct.id, earlier, next_at, "EURUSD")
        mt4_continuation.publish_all(db)
        db.flush()

        assert db.get(CompositeMinute, (live_revision.id, start)) is not None
        assert db.get(CompositeMinute, (live_revision.id, start + 60000)) is not None
        assert db.get(CompositeMinute, (live_revision.id, late[0])) is not None

        head = db.get(CompositeMinute, (live_revision.id, start))
        old = head.source_revision_id
        revised = [*earlier[0][:-1], "1.09992"]
        save_minutes(db, acct.id, [revised], next_at + 60000, "EURUSD")
        acct.snapshot["captured_at"] += 60000
        monkeypatch.setattr(mt4_continuation, "now_ms", lambda: next_at + 60000)
        mt4_continuation.publish_all(db)
        db.flush()
        assert head.source_revision_id != old


def test_same_second_price_change_and_repeated_heartbeat(database, monkeypatch):
    from alerts.storage import LiveState

    other = ready(database, monkeypatch)
    with database.begin() as db:
        start = db.get(CompositeRevision, other).seam
        at = start + 61000
        acct = Account(identity=dict(environment="demo", broker="Dukascopy", server="demo"),
            token_hash="demo", generation=1, sequence=1, snapshot=dict(captured_at=at,
            broker_online=True, ea_online=True, instruments=[dict(symbol="EURUSD", tick_size="0.00001")],
            quotes={"EURUSD": dict(bid="1.10000", ask="1.10010", observed_at=at)}))
        db.add(acct)
        db.flush()
        mt4_continuation.register(db, db.get(MarketDataset, identity().key), acct)
        db.flush()
        target = mt4_continuation.identity_for(acct.id, acct.identity, "EURUSD")
        state = db.get(LiveState, target.key)
        base = state.revision
        for seq, bid in enumerate(("1.10000", "1.10009", "1.10000", "1.10000"), 1):
            acct.snapshot["quotes"]["EURUSD"]["bid"] = bid
            acct.snapshot["captured_at"] = at + seq * 100
            mt4_continuation.publish(db, acct.id, acct.identity, acct.snapshot, 1, seq,
                                     state, target, at + seq * 100)
            assert state.revision == base + min(seq, 3)
        assert state.quote["received_at"] == at + 300
        assert not mt4_continuation.snapshot(target.model_dump(), state, at + 15001, True)["quote_ready"]


@pytest.mark.parametrize("code,failures,attempts", [
    ("40P01", 1, 2), ("40001", 1, 2), ("40P01", 2, 2), ("08006", 1, 1), (None, 1, 1),
])
def test_quote_retry_only_after_explicit_rollback(monkeypatch, code, failures, attempts):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from alerts.trading import worker
    from sqlalchemy.exc import OperationalError

    opened, fenced = [], []

    @contextmanager
    def transaction():
        opened.append(object())
        yield opened[-1]
        if len(opened) <= failures:
            raise OperationalError(None, None, SimpleNamespace(sqlstate=code))

    monkeypatch.setattr(worker, "transaction", transaction)
    monkeypatch.setattr(worker.runtime_health, "assert_current", fenced.append)
    monkeypatch.setattr(mt4_continuation, "publish_all", lambda db, ident: (db, ident))
    if failures == attempts:
        with pytest.raises(OperationalError):
            worker._publish_quotes("demo")
    else:
        assert worker._publish_quotes("demo") == (opened[-1], "demo")
    assert len(opened) == attempts and opened == fenced
