"""Run with the same isolated PG14.24 fixture as the dispatch race tests."""

from statistics import median, quantiles
from time import perf_counter

import pytest
from alerts.storage import Base
from alerts.trading import workflow
from sqlalchemy import event
from test_trading_postgres import pg as pg
from test_trading_workflow import seed


@pytest.mark.parametrize("count", [20, 500])
def test_workflow_db_budget(pg, count):
    engine, factory = pg
    Base.metadata.create_all(engine)
    with factory.begin() as db:
        acct = seed(db, count)
    with factory.begin() as db:
        reads = []
        event.listen(db.connection(), "before_cursor_execute", lambda *args: reads.append(1))
        workflow.page(db, acct)
        for iteration in range(3):
            reads.clear()
            times = []
            for _ in range(100):
                begin = perf_counter()
                page = workflow.page(db, acct)
                times.append((perf_counter() - begin) * 1000)
                assert len(page["plans"]) == 20
            p95 = quantiles(times, n=100)[94]
            print(
                "plans",
                count,
                "run",
                iteration + 1,
                "sql",
                len(reads) / 100,
                "ms median/p95/max",
                round(median(times), 2),
                round(p95, 2),
                round(max(times), 2),
            )
            assert p95 < 500 and len(reads) <= 1200


def test_committed_snapshot_to_worker(pg, monkeypatch):
    """Time a real PG commit through the notification loop to tick, without an EA."""
    from queue import Queue
    from threading import Event, Thread

    from alerts import storage
    from alerts.publication_wakeup import OMS_CHANNEL, notify
    from alerts.trading import models as m
    from alerts.trading import worker
    from test_trading_commands import snapshot

    engine, factory = pg
    Base.metadata.create_all(engine)
    monkeypatch.setattr(storage, "engine", engine)
    monkeypatch.setattr(storage, "Session", factory)
    with factory.begin() as db:
        snap = snapshot().model_dump(mode="json")
        acct = m.Account(
            identity=snap["identity"],
            snapshot=snap,
            enabled=True,
            token_hash="isolated",
            sequence=1,
            observed_at=storage.now_ms(),
        )
        db.add(acct)
        db.flush()
        aid = acct.id
    queue = Queue()
    original = worker.tick

    def observe(db, acct):
        started = perf_counter()
        original(db, acct)
        queue.put((acct.sequence, started))

    monkeypatch.setattr(worker, "tick", observe)
    stop = Event()
    thread = Thread(target=worker.loop, args=(stop,), daemon=True)
    thread.start()
    try:
        assert queue.get(timeout=4)[0] == 1
        for run in range(3):
            times = []
            for i in range(100):
                seq = run * 100 + i + 2
                with factory.begin() as db:
                    account = db.get(m.Account, aid, with_for_update=True)
                    account.sequence = seq
                    account.observed_at = storage.now_ms()
                    account.snapshot = dict(snapshot().model_dump(mode="json"), sequence=seq)
                    if i != 50:
                        notify(db, OMS_CHANNEL)
                    db.flush()
                    start = perf_counter()
                seen = 0
                while seen < seq:
                    seen, checked = queue.get(timeout=3)
                delay = checked - start
                assert seen == seq and 0 <= delay < 2
                times.append(delay * 1000)
            print(
                "commit to tick, ms p50/p95/max",
                median(times),
                quantiles(times, n=100)[94],
                max(times),
            )
    finally:
        stop.set()
        thread.join(timeout=5)
        assert not thread.is_alive()
