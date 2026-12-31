"""PostgreSQL watchdog integration using a task-owned schema."""

from test_trading_postgres import pg as pg


def test_capacity_recovery_postgres(pg, monkeypatch):
    from alerts import storage
    from test_mt4_continuation import exercise_capacity_patrol

    engine, factory = pg
    monkeypatch.setattr(storage, "Session", factory)
    storage.bootstrap(engine)
    exercise_capacity_patrol(factory, monkeypatch)
