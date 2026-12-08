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
    Base.metadata.create_all(engine)
    snap = snapshot()
    with factory.begin() as db:
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("fixture"),
                         enabled=True, snapshot=snap.model_dump(), observed_at=snap.captured_at,
                         generation=1, sequence=1)
        db.add(acct)
        db.flush()
        query = approved(db, acct)
        return acct.id, query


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
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "bi62_equity_history"
        assert connection.scalar(text("SELECT value FROM preferences WHERE key='trading-fixture-kept'")) == {"kept": True}
        assert {t.name for t in TRADING_TABLES} <= set(inspect(connection).get_table_names())
    # Verify the new persisted model can actually be used after migration.
    aid, _ = seed(engine, factory)
    with factory() as db:
        assert service.state(db, service.account(db, aid))["identity"]["environment"] == "demo"
