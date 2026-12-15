"""Real PostgreSQL concurrency and migration tests in task-owned schemas only."""

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from alembic.config import Config
from alerts.config import settings
from alerts.storage import Base
from alerts.trading import bridge, service
from alerts.trading import models as m
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import sessionmaker
from test_trading_commands import approved, snapshot

TRADING_TABLES = [t for t in Base.metadata.sorted_tables if t.name.startswith("trading_")]


@pytest.fixture
def pg(monkeypatch):
    url = os.environ.get("TRADING_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Explicit isolated TRADING_TEST_POSTGRES_URL required")
    root = create_engine(url)
    if root.dialect.name != "postgresql" or not root.url.database.endswith("_test"):
        pytest.fail("Only an isolated PostgreSQL *_test database is accepted")
    schema = "trading_test_" + uuid.uuid4().hex
    with root.begin() as connection:
        assert connection.scalar(text("SHOW server_version_num")) == "140024"
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped = root.url.update_query_dict({"options": "-csearch_path=" + schema})
    engine = create_engine(scoped, pool_size=8, max_overflow=0)
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(settings, "database_url", scoped.render_as_string(hide_password=False))
    try:
        yield engine, factory
    finally:
        engine.dispose()
        with root.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root.dispose()


def seed(engine, factory):
    from conftest import trading_heartbeats

    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    snap = snapshot()
    with factory.begin() as db:
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("fixture"),
                         enabled=True, snapshot=snap.model_dump(), observed_at=snap.captured_at,
                         generation=1, sequence=1)
        db.add(acct)
        db.flush()
        query = approved(db, acct)
        return acct.id, query


def test_overview_refresh_budget_and_review_lock(pg):
    import json
    from statistics import median
    from time import perf_counter
    from types import SimpleNamespace

    from alerts.trading import equity, monthly
    from sqlalchemy import event

    engine, factory = pg
    Base.metadata.create_all(engine)
    ctx = SimpleNamespace(agent_id="phone")
    snap = snapshot().model_dump(mode="json")
    with factory.begin() as db:
        for i in range(10):
            db.add(m.Account(id=str(i), identity=snap["identity"], snapshot=snap, token_hash=str(i)))
        db.flush()
        db.add_all(m.Grant(agent_id=ctx.agent_id, account_id=str(i)) for i in range(10))
        db.add_all(m.EquityHour(account_id="0", hour=hour * 3600000, currency="USD", equity="10000")
                   for hour in range(snap["captured_at"] // 3600000 - 720, snap["captured_at"] // 3600000))
    with factory.begin() as reader:
        selected = service.review_account(reader, "0", ctx)
        monthly.history(reader, selected, SimpleNamespace(year=None))
        with factory.begin() as writer:
            writer.execute(text("SET LOCAL lock_timeout='500ms'"))
            service.account(writer, "0")
    durations, counts, sizes = [], [], []
    reads = []
    event.listen(engine, "before_cursor_execute", lambda c, cur, sql, *args:
                 reads.append(1) if sql.startswith("SELECT") else None)
    for n in range(101):
        reads.clear()
        start = perf_counter()
        with factory.begin() as db:
            summary = service.projections(db, ctx)
            overview, = service.projections(db, ctx, "0")
            account = service.review_account(db, "0", ctx)
            curve = equity.history(db, account, SimpleNamespace(year=None, period="6m", granularity="day"))
            pnl = monthly.history(db, account, SimpleNamespace(year=None))
            size = len(json.dumps([summary, overview, curve, pnl], ensure_ascii=False).encode())
        if n:
            sizes.append(size)
            counts.append(len(reads))
            durations.append((perf_counter() - start) * 1000)
    assert max(counts) <= 20
    print("overview", max(counts), max(sizes), median(durations), sorted(durations)[94])


def test_review_and_management_concurrency(pg):
    from time import perf_counter
    from types import SimpleNamespace

    from alerts.trading import management, monthly

    engine, factory = pg
    ident, _ = seed(engine, factory)
    ctx = SimpleNamespace(agent_id="phone")
    with factory.begin() as db:
        db.add(m.Grant(account_id=ident, agent_id=ctx.agent_id))
    for run in range(3):
        barrier = threading.Barrier(4)

        def exercise(role):
            elapsed, locks, intervals = [], [], []
            previous = None
            barrier.wait(timeout=10)
            for i in range(30):
                start = perf_counter()
                with factory.begin() as db:
                    if role == "overview":
                        if hasattr(service, "projections"):
                            service.projections(db, ctx, ident)
                        else:
                            service.state(db, db.get(m.Account, ident))
                    elif role == "review":
                        read = getattr(service, "review_account", service.account)
                        monthly.history(db, read(db, ident, ctx), SimpleNamespace(year=None))
                    else:
                        acct = service.account(db, ident)
                        locks.append(perf_counter() - start)
                        if role == "sync":
                            frame = snapshot()
                            frame.sequence = 2 + 30 * run + i
                            bridge.sync(db, acct, acct.generation, frame)
                        else:
                            management.tick(db, acct)
                            if previous is not None:
                                intervals.append(start - previous)
                            previous = start
                elapsed.append(perf_counter() - start)
            return [round(sorted(xs)[int(len(xs) * .95)] * 1000, 2) for xs in (elapsed, locks, intervals) if xs]

        with ThreadPoolExecutor(max_workers=4) as workers:
            names = ("overview", "review", "sync", "management")
            print("P95 ms", dict(zip(names, workers.map(exercise, names))))
        with factory.begin() as db:
            assert db.get(m.Account, ident).sequence == 31 + run * 30


def test_terminal_millisecond_checkpoint_and_quote_with_full_display_pool(pg, monkeypatch):
    from alerts import mt4_continuation as mt
    from alerts.market_datasets import register_dataset
    from alerts.storage import LiveState, ObservedMinute, now_ms
    from alerts.trading.btc_feed import save_minutes

    engine, factory = pg
    Base.metadata.create_all(engine)
    at = now_ms()
    start = at // 60000 * 60000 - 60000
    monkeypatch.setattr("alerts.display_observations.MAX_GLOBAL_MINUTES", 0)
    with factory.begin() as db:
        binding = dict(environment="demo", broker="Dukascopy")
        identity = mt.identity_for("test", binding, "BTCUSD")
        register_dataset(db, identity, logical_symbol="BTCUSD", label="BTCUSD", calendar="utc0",
                         precision=1, volume_kind="unavailable", volume_unit=None)
        state = LiveState(dataset_id=identity.key)
        db.add(state)
        save_minutes(db, "test", [[start, "100", "105", "99", "102"]], at)
        db.flush()
        snap = dict(captured_at=at, broker_online=True, ea_online=True,
                    quotes={"BTCUSD": dict(observed_at=at, bid="103", ask="104")})
        mt.publish(db, "test", binding, snap, 1, 1, state, identity, at)
        db.flush()
        assert state.confirmed_end == start + 60000
        assert db.scalar(select(ObservedMinute)).content["close"] == "103"


def test_concurrent_http_mcp_submit_and_duplicate_workers(pg):
    engine, factory = pg
    aid, query = seed(engine, factory)
    ready = threading.Barrier(6)

    def submit(index):
        ready.wait(timeout=10)
        with factory.begin() as db:
            acct = service.account(db, aid)
            return service.submit_command(db, acct, query.model_copy(update={
                "idempotency_key": "http" if index % 2 else "mcp"}))["id"]

    with ThreadPoolExecutor(max_workers=6) as executor:
        ids = list(executor.map(submit, range(6)))
    assert len(set(ids)) == 1
    with factory() as db:
        assert len(list(db.scalars(select(m.Command)))) == 1

    def dispatch(_):
        with factory.begin() as db:
            return bridge.dispatch(db, service.account(db, aid), 1)

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(dispatch, range(4)))
    assert sum(result is not None for result in results) == 1


def test_result_lost_and_process_restart_never_dispatch_again(pg):
    engine, factory = pg
    aid, query = seed(engine, factory)
    with factory.begin() as db:
        service.submit_command(db, service.account(db, aid), query)
    with factory.begin() as db:
        assert bridge.dispatch(db, service.account(db, aid), 1)
    engine.dispose()  # Fresh connections/process-like restart, ledger remains.
    with factory.begin() as db:
        acct = service.account(db, aid)
        acct.observed_at = 1
        generation = bridge.connect(db, acct, "fixture")
        assert bridge.dispatch(db, acct, generation) is None
        assert db.scalar(select(m.Command.state)) == "unknown"


def test_predecessor_migration_preserves_market_and_is_repeatable(pg):
    engine, factory = pg
    config = Config("alembic.ini")
    command.upgrade(config, "bf59_history_block_sharing")
    with engine.begin() as connection:
        # This is a deployed predecessor, not bootstrap with current trading metadata.
        assert not any(t.startswith("trading_") for t in inspect(connection).get_table_names())
        connection.execute(text("INSERT INTO preferences (key,value) VALUES (:key,CAST(:value AS JSON))"),
                           {"key": "trading-fixture-kept", "value": '{"kept":true}'})
        connection.execute(text("""
            INSERT INTO briefing_plans (id, enabled, group_ids, revision, next_run_at, created_at, updated_at)
            VALUES ('daily-morning', true, '[]'::json, 4, 123, 1, 1)
        """))
        connection.execute(text("""
            INSERT INTO briefing_reports (id, plan_id, mode, scheduled_for, cutoff_at, status,
                                          attempt, snapshot, body, created_at, finished_at)
            VALUES ('historical-report', 'daily-morning', 'scheduled', 1, 1, 'ready', 1,
                    '{}'::json, CAST(:body AS JSON), 1, 1)
        """), {"body": '{"archived":true}'})
        connection.execute(text("""
            INSERT INTO notifications (id, kind, payload, status, created_at)
            VALUES ('pending-briefing', 'briefing', '{}'::json, 'pending', 1),
                   ('quiet-briefing', 'briefing', '{}'::json, 'quiet', 1)
        """))
        connection.execute(text("""
            INSERT INTO outbox (id, notification_id, status, attempts, next_at)
            VALUES ('pending-outbox', 'pending-briefing', 'pending', 0, 1)
        """))
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "bk67_oms_positions"
        assert connection.scalar(text("SELECT value FROM preferences WHERE key='trading-fixture-kept'")) == {"kept": True}
        plan = connection.execute(text("SELECT enabled, next_run_at, revision FROM briefing_plans WHERE id='daily-morning'")).one()
        assert tuple(plan) == (False, None, 5)
        assert connection.scalar(text("SELECT body FROM briefing_reports WHERE id='historical-report'")) == {"archived": True}
        assert connection.scalar(text("SELECT status FROM outbox WHERE id='pending-outbox'")) == "cancelled"
        assert connection.scalar(text("SELECT error FROM outbox WHERE id='pending-outbox'")) == "市场简报功能已退役"
        assert connection.scalar(text("SELECT status FROM notifications WHERE id='pending-briefing'")) == "recorded"
        assert connection.scalar(text("SELECT status FROM notifications WHERE id='quiet-briefing'")) == "recorded"
        assert {t.name for t in TRADING_TABLES} <= set(inspect(connection).get_table_names())
    # Verify the new persisted model can actually be used after migration.
    aid, _ = seed(engine, factory)
    with factory() as db:
        assert service.state(db, service.account(db, aid))["identity"]["environment"] == "demo"


def test_concurrent_amendment_does_not_duplicate_authority(pg, tmp_path):
    from conftest import trading_heartbeats
    from test_trading_revisions import open_once

    from adapters.mt4.agent.mock import MockTerminal

    engine, factory = pg
    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    snap = snapshot()
    with factory.begin() as db:
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("test"),
            enabled=True, snapshot=snap.model_dump(), generation=1, observed_at=snap.captured_at, sequence=1)
        db.add(acct)
        db.flush()
        aid = acct.id
    terminal = MockTerminal(tmp_path / "demo.db", snap.model_dump())
    q = open_once(factory, aid, terminal)
    terminal.close()
    barrier = threading.Barrier(4)

    def apply(_):
        barrier.wait(timeout=10)
        with factory.begin() as db:
            return service.idempotent(db, service.account(db, aid), q, service.apply_plan)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(apply, range(4)))
    assert all(result == results[0] for result in results)
    with factory.begin() as db:
        assert db.scalar(select(m.Plan.approved_version)) == 2
        assert list(db.scalars(select(m.Assignment.generation).where(m.Assignment.ended_at.is_(None)))) == [2]
        assert len(list(db.scalars(select(m.Command)))) == 1
