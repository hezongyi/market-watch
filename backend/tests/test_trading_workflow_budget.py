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
