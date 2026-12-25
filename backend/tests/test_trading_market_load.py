"""Isolated PG14.24 load probe, intentionally outside normal CI."""

import os
import resource
import time

import pytest
from alerts import mt4_continuation, storage
from alerts.trading import models as m
from alerts.trading.btc_feed import save_minutes
from alerts.trading.candle_quality import STRICT
from alerts.trading.entry_quality import evaluate
from alerts.trading.schemas import PriceSignal
from sqlalchemy import event, text
from test_composite_preparation import ready
from test_market_contracts import identity
from test_trading_postgres import pg  # noqa: F401


@pytest.mark.skipif(os.environ.get("OMS_MARKET_LOAD") != "1", reason="opt-in isolated load test")
def test_evaluate_pg(pg, monkeypatch):  # noqa: F811
    from alerts.trading.market_compute import advance

    engine, factory = pg
    storage.bootstrap(engine)
    monkeypatch.setattr(storage, "Session", factory)
    other = ready(factory, monkeypatch)
    with factory.begin() as db:
        seam = db.get(storage.CompositeRevision, other).seam
        at = seam + 4 * 3600000 + 1000
        monkeypatch.setattr(mt4_continuation, "now_ms", lambda: at)
        acct = m.Account(
            identity=dict(environment="demo", broker="Dukascopy", server="demo"),
            enabled=True,
            token_hash="demo",
            generation=1,
            sequence=1,
            snapshot=dict(
                captured_at=at,
                broker_online=True,
                ea_online=True,
                instruments=[dict(symbol="EURUSD", tick_size="0.00001")],
                quotes={"EURUSD": dict(bid="1.12001", ask="1.12010", observed_at=at)},
            ),
        )
        db.add(acct)
        db.flush()
        head = mt4_continuation.register(db, db.get(storage.MarketDataset, identity().key), acct)
        rev = db.get(storage.CompositeRevision, head.active_revision_id)
        save_minutes(
            db, acct.id, [[seam + i * 60000, *["1.12001"] * 4] for i in range(240)], at, "EURUSD"
        )
        db.flush()
        mt4_continuation.publish_all(db)
        db.flush()
    from alerts.history_artifacts import artifact_tick

    while artifact_tick(rev.history_version_id):
        pass
    for _ in range(30):
        if advance(rev.id, "H4", at) == "ready":
            break
    else:
        pytest.fail("not ready")
    signal = PriceSignal(
        composite_id=head.id,
        revision_id=rev.id,
        history_version_id=rev.history_version_id,
        mapping_id=rev.mapping_id,
        calendar="ny17",
        timeframe="H4",
        direction="below",
        base="1.1",
    )
    from types import SimpleNamespace

    from alerts.config import settings
    from alerts.trading.market_decisions import record

    monkeypatch.setattr(settings, "oms_compute_pairs", frozenset({f"{acct.id}:EURUSD"}))
    clock = storage.now_ms() + 1
    calls = []

    @event.listens_for(engine, "before_cursor_execute")
    def measured(*args):
        calls.append(1)

    for count in (1, 10, 50):
        with factory.begin() as db:
            for idx in range(1 if count == 1 else 2 if count == 10 else 11, count + 1):
                plan = m.Plan(
                    id=str(idx), account_id=acct.id, version=1, approved_version=1, state="active"
                )
                db.add(plan)
                db.flush()
                db.add(
                    m.Revision(
                        plan_id=plan.id,
                        account_id=acct.id,
                        version=1,
                        spec={
                            "steps": [{"id": "entry", "condition": {"signal": signal.model_dump()}}]
                        },
                        digest="fixture",
                    )
                )
        durations = []
        with engine.connect() as conn:
            initial = conn.scalar(text("select pg_current_wal_insert_lsn()"))
        calls.clear()
        cpu = time.process_time()
        for i in range(100):
            started = time.monotonic()
            with factory.begin() as db:
                for idx in range(count):
                    _, bar, _, level, _ = evaluate(
                        db,
                        signal,
                        "EURUSD",
                        clock + i,
                        STRICT,
                        latest=False,
                        cutoff=at - 1000,
                        account_id=acct.id,
                    )
                    assert bar["close"] == "1.12001" and str(level) == "1.1"
                    # Reuse the fixed price fixture, isolating the event key per sample
                    # so that all 6100 evaluations pay the actual decision write cost.
                    step = SimpleNamespace(
                        id=f"trial-{count}-{i}", intent=SimpleNamespace(symbol="EURUSD")
                    )
                    record(
                        db,
                        acct,
                        db.get(m.Plan, str(idx + 1)),
                        step,
                        signal,
                        clock + i,
                        bar["end"],
                        clock + 300000,
                        "no_cross",
                        {"close": bar["close"], "threshold": str(level)},
                    )
            durations.append(1000 * (time.monotonic() - started))
        with engine.connect() as conn:
            wal = conn.scalar(
                text("select pg_wal_lsn_diff(pg_current_wal_insert_lsn(),:lsn)"), {"lsn": initial}
            )
        print(
            dict(
                plans=count,
                events=100,
                sql=len(calls) - 1,
                cpu=round(time.process_time() - cpu, 3),
                rss_kb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                wal=int(wal),
                p95=round(sorted(durations)[94], 2),
                max_ms=round(max(durations), 2),
            ),
            flush=True,
        )
        assert sorted(durations)[94] < 2000

    with factory.begin() as db:
        assert (
            db.query(m.Event).filter_by(account_id=acct.id, kind="market_close_checked").count()
            == 6100
        )

    # Concurrent chart reader and two independent Demo accounts. Measure from
    # the snapshot commit through publication and a persisted observation.
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from alerts.composite_chart import chart_page
    from alerts.trading.inputs import observation

    with factory.begin() as db:
        second = m.Account(
            identity=dict(acct.identity, server="second"),
            enabled=True,
            token_hash="second",
            generation=1,
            sequence=1,
            snapshot=acct.snapshot,
        )
        db.add(second)
        db.flush()
        alt = mt4_continuation.register(db, db.get(storage.MarketDataset, identity().key), second)
        db.flush()
        assert alt.active_revision_id != rev.id
    start = Barrier(3, timeout=30)

    def watch(aid, rid, base):
        durations = []
        for i in range(100):
            start.wait()
            bid = f"1.{base + i:05d}"
            with factory.begin() as db:
                a = db.get(m.Account, aid)
                a.sequence += 1
                quote = dict(bid=bid, ask=f"1.{base + i + 1:05d}", observed_at=at)
                a.snapshot = dict(a.snapshot, quotes=dict(EURUSD=quote))
            tick = time.monotonic()
            with factory.begin() as db:
                mt4_continuation.publish_all(db, aid)
            with factory.begin() as db:
                observed, owned = observation(db, db.get(storage.CompositeRevision, rid), at)
                assert owned and observed["quote_ready"] and observed["quote"]["bid"] == bid
                db.add(storage.Preference(key=f"test:{aid}:{i}", value={"bid": bid}))
            durations.append(1000 * (time.monotonic() - tick))
        return sorted(durations)[94]

    def charts():
        for _ in range(100):
            start.wait()
            with factory.begin() as db:
                page = chart_page(db, head.id, "H4", count=20, revision_id=rev.id, now=at)
                assert page["bars"]

    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [
            pool.submit(watch, acct.id, rev.id, 12000),
            pool.submit(watch, second.id, alt.active_revision_id, 22000),
            pool.submit(charts),
        ]
        for task in jobs:
            if task.exception():
                raise task.exception()
        p95 = [task.result() for task in jobs[:2]]
        print(dict(quote_commit_to_observation_ms=p95), flush=True)
        assert max(p95) < 1000
