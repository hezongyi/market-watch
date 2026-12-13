import pytest
from alerts import managed_continuation, mt4_continuation
from alerts.capabilities.context import CapabilityError
from alerts.composite_chart import chart_page
from alerts.composite_quotes import live_snapshot
from alerts.storage import CompositeRevision, MarketDataset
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
