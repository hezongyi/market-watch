"""Real PostgreSQL lease/rollback/migration checks, only in a unique test schema."""

import importlib.util
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alerts import provider_cache as cache
from alerts import provider_chart as upstream
from alerts import storage
from alerts.storage import Preference, ProviderBar, ProviderDataset
from sqlalchemy import create_engine, event, func, inspect, select, text
from sqlalchemy.orm import sessionmaker
from test_provider_cache import META, page

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"), reason="Requires isolated PostgreSQL"
)


@pytest.fixture
def provider_pg(monkeypatch):
    # HTTP contracts must not bootstrap the shared acceptance database or start
    # supplier threads merely because their TestClient enters the API lifespan.
    from alerts import api, provider_chart, provider_service, provider_transport

    monkeypatch.setattr(api, "bootstrap", lambda: None)
    monkeypatch.setattr(provider_chart, "warm_clients", lambda: None)
    monkeypatch.setattr(provider_transport, "start", lambda _: None)
    monkeypatch.setattr(provider_service, "start", lambda: None)
    monkeypatch.setattr(provider_service, "stop", lambda: None)
    url = os.environ["TEST_POSTGRES_URL"]
    admin = create_engine(url, pool_size=1, max_overflow=0)
    schema = "provider_" + uuid.uuid4().hex
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))
    isolated = create_engine(
        url, connect_args={"options": f"-csearch_path={schema}"}, pool_size=2, max_overflow=0
    )
    storage.Base.metadata.create_all(isolated)
    factory = sessionmaker(isolated, expire_on_commit=False)
    with factory.begin() as db:
        db.add(Preference(key="oms.minimum_workflow_format", value={"minimum": 1}))
    monkeypatch.setattr(storage, "Session", factory)
    try:
        yield factory, isolated
    finally:
        isolated.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


def test_shared_waiters_have_independent_deadlines_and_only_one_upstream_fetch(
    provider_pg, monkeypatch
):
    started, finish = threading.Event(), threading.Event()
    calls = []

    def fetch(meta, frame, before, count, **kwargs):
        calls.append(count)
        started.set()
        assert finish.wait(3)
        return page(before - count * 1000, before)

    monkeypatch.setattr(upstream, "native_page", fetch)
    cache.ensure(META, "M5")
    with ThreadPoolExecutor(max_workers=3) as pool:
        owner = pool.submit(cache.read, META, "M5", 1000000, 200, deadline=time.monotonic() + 4)
        assert started.wait(2)
        short = pool.submit(cache.read, META, "M5", 1000000, 80, deadline=time.monotonic() + 0.15)
        survivor = pool.submit(cache.read, META, "M5", 1000000, 100, deadline=time.monotonic() + 4)
        try:
            with pytest.raises(TimeoutError):
                short.result(timeout=2)
            assert not owner.done() and not survivor.done()
        finally:
            finish.set()
        assert len(owner.result(timeout=2)["bars"]) == 200
        assert len(survivor.result(timeout=2)["bars"]) == 100
    assert calls == [200], "a timed-out waiter cannot cancel or duplicate shared acquisition"


def test_claim_fences_competing_owners_and_rollback_is_atomic(provider_pg):
    factory, _ = provider_pg
    key = cache.ensure(META, "M5")
    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = list(pool.map(lambda _: cache.claim(key), range(4)))
    leases = [x for x in claims if x is not None]
    assert len(leases) == 1
    old = leases[0]
    with factory.begin() as db:
        db.get(ProviderDataset, key).lease_until = 0
    successor = cache.claim(key)
    with pytest.raises(TimeoutError):
        cache.commit_page(key, old, page(1000, 2000), 2000, cache.now_ms())
    invalid = {**page(1000, 2000), "coverage": [[0, 3000]]}
    with pytest.raises(ValueError):
        cache.commit_page(key, successor, invalid, 2000, cache.now_ms())
    with factory.begin() as db:
        assert db.scalar(select(func.count()).select_from(ProviderBar)) == 0
        assert db.get(ProviderDataset, key).coverage == []
    cache.release(key, old)
    with factory.begin() as db:
        assert db.get(ProviderDataset, key).lease_token == successor[0]
    cache.commit_page(key, successor, page(1000, 2000), 2000, cache.now_ms())
    cache.release(key, successor)


def test_bulk_4000_commit_range_and_migration_roundtrip(provider_pg):
    factory, engine = provider_pg
    key = cache.ensure(META, "M5")
    lease = cache.claim(key)
    cache.commit_page(key, lease, page(0, 4000000, boundary=True), 4000000, cache.now_ms())
    cache.release(key, lease)
    assert len(cache.snapshot(key, 4000000, 4000)["bars"]) == 4000
    with factory.begin() as db:
        assert db.scalar(select(func.count()).select_from(ProviderBar)) == 4000
    path = Path(__file__).resolve().parents[2] / "migrations/versions/m14_provider_cache.py"
    spec = importlib.util.spec_from_file_location("provider_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    # The isolated schema contains no managed data in provider tables. Drop only
    # these new tables to test the exact migration, leaving unrelated tables intact.
    with engine.begin() as conn:
        migration.op = Operations(MigrationContext.configure(conn))
        migration.downgrade()
        assert inspect(conn).has_table("candles")
        for _ in range(2):
            migration.upgrade()
            assert inspect(conn).has_table("provider_interests")
            assert "indicators" in {
                c["name"] for c in inspect(conn).get_columns("provider_interests")
            }
            migration.downgrade()
        migration.upgrade()


def test_revision_migration_backfills_existing_observations_and_preserves_bars(provider_pg):
    factory, engine = provider_pg
    key = cache.ensure(META, "M5")
    lease = cache.claim(key)
    cache.commit_page(key, lease, page(1000, 4000), 4000, 123456)
    cache.release(key, lease)
    path = Path(__file__).resolve().parents[2] / "migrations/versions/n15_provider_revisions.py"
    spec = importlib.util.spec_from_file_location("revision_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    before = cache.snapshot(key, 4000, 3)["bars"]
    with engine.begin() as conn:
        migration.op = Operations(MigrationContext.configure(conn))
        migration.downgrade()
        assert "changed_at" not in {c["name"] for c in inspect(conn).get_columns("provider_bars")}
        migration.upgrade()
    with factory.begin() as db:
        bars = list(db.scalars(select(ProviderBar).where(ProviderBar.dataset_id == key)))
        assert len(bars) == 3 and all(bar.changed_at == 123456 for bar in bars)
    assert cache.snapshot(key, 4000, 3)["bars"] == before


def test_history_response_is_repeatable_read_snapshot_during_revision(provider_pg, monkeypatch):
    from sqlalchemy import event
    from test_provider_cache import seed
    _, engine = provider_pg
    clock = [100000]
    monkeypatch.setattr(cache, 'now_ms', lambda: clock[0])
    key = seed(META, 'M5', 10000, page(1000, 10000))
    read_done, revision_done = threading.Event(), threading.Event()
    selects = []
    reader_ident = []
    def pause_after_select(conn, cursor, statement, params, context, many):
        if threading.get_ident() not in reader_ident or not statement.lstrip().upper().startswith('SELECT'):
            return
        selects.append(statement)
        if 'provider_datasets' in statement and not read_done.is_set():
            read_done.set()
            assert revision_done.wait(4)
    event.listen(engine, 'after_cursor_execute', pause_after_select)
    def reader():
        reader_ident.append(threading.get_ident())
        return cache.snapshot(key, 10000, 5)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(reader)
            assert read_done.wait(3)
            clock[0] = 101000
            seed(META, 'M5', 6000, page(5000, 6000, close='5'))
            revision_done.set()
            original = pending.result(timeout=3)
        assert len(selects) >= 2, 'metadata and bars use an explicit repeatable-read transaction'
        assert original['as_of'] == 100000 and original['cache_revision'] == 1
        # The changed bar is in the response window; pairing old bars with a
        # new metadata version would incorrectly suppress the subscription reset.
        assert original['bars'][0]['close'] == '2'
        current = cache.snapshot(key, 10000, 6)
        assert current['as_of'] == 101000 and current['cache_revision'] == 2
        assert current['bars'][1]['close'] == '5'
        empty = cache.ensure({**META, 'symbol': 'EMPTY_SNAPSHOT'}, 'M5')
        assert cache.snapshot(empty, 10000, 5)['bars'] == []
    finally:
        revision_done.set()
        event.remove(engine, 'after_cursor_execute', pause_after_select)


def test_snapshot_statement_timeout_preserves_error_type_and_recovers(provider_pg):
    from test_provider_cache import seed

    _, engine = provider_pg
    key = seed(META, "M5", 10000, page(1000, 10000))

    def delay_bars(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT") and "provider_bars" in statement:
            cursor.execute("SELECT pg_sleep(1)")

    event.listen(engine, "before_cursor_execute", delay_bars)
    token = cache.DEADLINE.set(time.monotonic() + 0.1)
    try:
        with pytest.raises(TimeoutError, match="数据库读取超过时间预算"):
            cache.snapshot(key, 10000, 5)
    finally:
        cache.DEADLINE.reset(token)
        event.remove(engine, "before_cursor_execute", delay_bars)
    assert len(cache.snapshot(key, 10000, 5)["bars"]) == 5


@pytest.mark.parametrize('replace', [False, True])
def test_old_warmer_cannot_overwrite_expanded_or_recreated_task(provider_pg, monkeypatch, replace):
    from alerts import provider_service as service
    from alerts.provider_history_policy import prefetch_capabilities, save_prefetch
    from alerts.storage import ProviderInterest
    from test_provider_cache import seed
    factory, _ = provider_pg
    values = prefetch_capabilities()['sources']
    values['oanda'] = {'initial_bars': 0, 'reserve_bars': 3}
    save_prefetch(values)
    key = seed(META, 'M5', 100000, page(99000, 100000))
    service.activate('race', key, 100000, 3, latest=True)
    ident = service.interest_id('race', 'read:' + key + ':latest')
    started, finish = threading.Event(), threading.Event()
    def fetch(meta, frame, before, count, **kwargs):
        started.set()
        assert finish.wait(4)
        return page(before - count * 1000, before)
    monkeypatch.setattr(upstream, 'native_page', fetch)
    with factory.begin() as db:
        original_task = db.get(ProviderInterest, ident).targets[0]['task_id']
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(service.warm_step, 'oanda')
        assert started.wait(3)
        if replace:
            service.unsubscribe('race', 'read:' + key + ':latest')
        values['oanda']['reserve_bars'] = 10
        save_prefetch(values)
        service.activate('race', key, 100000, 10, latest=True)
        finish.set()
        worker.result(timeout=3)
    with factory.begin() as db:
        target = db.get(ProviderInterest, ident).targets[0]
        assert target['count'] == 10 and not target['done']
        assert target['task_id'] != original_task
        assert target['generation'] == 0
        assert db.scalar(select(func.count()).select_from(ProviderBar)) == 3, 'successful old worker page remains useful'


def test_concurrent_activation_preserves_finite_goal_until_settings_increase(provider_pg, monkeypatch):
    from alerts import provider_service as service
    from alerts.provider_history_policy import prefetch_capabilities, save_prefetch
    from alerts.storage import ProviderInterest
    from test_provider_cache import seed
    factory, _ = provider_pg
    values = prefetch_capabilities()['sources']
    values['oanda'] = {'initial_bars': 0, 'reserve_bars': 3}
    save_prefetch(values)
    key = seed(META, 'M5', 100000, page(95000, 100000))
    service.activate('race', key, 100000, 3, latest=True)
    service.warm_step('oanda')
    ident = service.interest_id('race', 'read:' + key + ':latest')
    with factory.begin() as db:
        assert db.get(ProviderInterest, ident).targets[0]['done']
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda n: service.activate('race', key, 110000, n, latest=True), [12, 10]))
    with factory.begin() as db:
        targets = db.get(ProviderInterest, ident).targets
        assert targets[0]['before'] == 100000, 'latest anchor stays fixed'
        assert len(targets) == 1 and targets[0]['count'] == 3
        assert targets[0]['done'], 'mandatory demand cannot restart completed optional reserve'
    values['oanda']['reserve_bars'] = 12
    save_prefetch(values)
    with factory.begin() as db:
        target = db.get(ProviderInterest, ident).targets[0]
        assert target['count'] == 12 and not target['done']


def test_snapshot_housekeeping_skips_a_locked_dataset(provider_pg):
    from test_provider_cache import seed
    factory, engine = provider_pg
    key = seed(META, 'M5', 10000, page(1000, 10000))
    with factory.begin() as db:
        db.get(ProviderDataset, key).accessed_at = 0

    touched_rows = []

    def record_update(_conn, cursor, _statement, _params, context, _executemany):
        if context.isupdate:
            touched_rows.append(cursor.rowcount)

    with factory.begin() as writer:
        writer.scalar(select(ProviderDataset).where(ProviderDataset.id == key).with_for_update())
        token = cache.DEADLINE.set(time.monotonic() + 10)
        event.listen(engine, 'after_cursor_execute', record_update)
        try:
            state = cache.snapshot(key, 10000, 5)
            assert len(state['bars']) == 5
            assert touched_rows == [0], 'the access update must complete and skip the locked row'
        finally:
            event.remove(engine, 'after_cursor_execute', record_update)
            cache.DEADLINE.reset(token)


@pytest.mark.parametrize('locked', ['dataset', 'interest'])
def test_optional_activation_does_not_block_cached_native_delivery(provider_pg, monkeypatch, locked):
    from alerts import provider_service as service
    from alerts.chart_query import DataQuery
    from alerts.storage import ProviderInterest
    from sqlalchemy.exc import DBAPIError
    from test_provider_cache import seed
    factory, _ = provider_pg
    key = seed(META, 'M5', 100000, page(90000, 100000))
    monkeypatch.setattr(upstream, 'metadata', lambda instrument: META)
    monkeypatch.setattr(upstream, 'native_page', lambda *a, **k: pytest.fail('cached demand'))
    body = DataQuery(instrument=META['id'], series_kind='provider', timeframe='M5',
                     before=100000, countBack=3, client='locked-activation',
                     native_history={'chart_count': 1, 'focused': True})
    service.activate(body.client, key, 100000, 3)
    ident = service.interest_id(body.client, 'read:' + key + ':history')
    entered = threading.Event()
    lock_errors = []
    original = service.activate
    def activate(*args, **kwargs):
        # Budget the optional write itself, not native planning or scheduling
        # on a busy CI runner. The error code proves lock_timeout wins over
        # the request's statement timeout; elapsed wall time alone cannot.
        token = cache.DEADLINE.set(time.monotonic() + 0.3)
        entered.set()
        try:
            return original(*args, **kwargs)
        except DBAPIError as error:
            lock_errors.append(getattr(error.orig, 'sqlstate', None))
            raise
        finally:
            cache.DEADLINE.reset(token)
    monkeypatch.setattr(service, 'activate', activate)
    def read():
        token = cache.DEADLINE.set(time.monotonic() + 10)
        try:
            return cache.data(body)
        finally:
            cache.DEADLINE.reset(token)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with factory.begin() as writer:
            if locked == 'dataset':
                writer.scalar(select(ProviderDataset).where(ProviderDataset.id == key).with_for_update())
            else:
                writer.scalar(select(ProviderInterest).where(ProviderInterest.id == ident).with_for_update())
            pending = pool.submit(read)
            try:
                assert entered.wait(10), 'cached read never reached optional activation'
                # The SQLSTATE below checks the lock. Allow the full request
                # budget for publishing the cached snapshot and returning it.
                result = pending.result(timeout=10)
            finally:
                writer.rollback()
    assert lock_errors == ['55P03'], 'optional activation must fail on the held lock'
    assert result['cache_hit'] and result['mandatory_count'] == 3
    assert len(result['bars']) >= 3


@pytest.mark.parametrize('native', [False, True])
def test_ready_history_activation_reuses_snapshot_connection(provider_pg, monkeypatch, native):
    from alerts import provider_service as service
    from alerts.chart_query import DataQuery
    from test_provider_cache import seed
    _, engine = provider_pg
    seed(META, 'M5', 100000, page(90000, 100000))
    monkeypatch.setattr(upstream, 'metadata', lambda instrument: META)
    monkeypatch.setattr(upstream, 'native_page', lambda *a, **k: pytest.fail('cached demand'))
    body = DataQuery(instrument=META['id'], series_kind='provider', timeframe='M5',
                     before=100000, countBack=3, client='pool-contention',
                     native_history={'chart_count': 1, 'focused': True} if native else None)
    entered = threading.Event()
    held = []
    original = service.activate
    def activate(*args, **kwargs):
        while engine.pool.checkedout() < engine.pool.size():
            held.append(engine.connect())
        # Start the short contention budget at the boundary under test. Native
        # capacity/snapshot setup must not consume it on a busy CI runner.
        token = cache.DEADLINE.set(time.monotonic() + 0.3)
        entered.set()
        try:
            # A second checkout fails directly, rather than relying solely on
            # a short wall-clock timeout to expose a connection-pool regression.
            with monkeypatch.context() as guard:
                guard.setattr(engine, 'connect', lambda *a, **k: pytest.fail('activation opened another connection'))
                return original(*args, **kwargs)
        finally:
            cache.DEADLINE.reset(token)
    monkeypatch.setattr(service, 'activate', activate)
    def read():
        token = cache.DEADLINE.set(time.monotonic() + 10)
        try:
            return cache.data(body)
        finally:
            cache.DEADLINE.reset(token)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(read)
        assert entered.wait(10)
        try:
            result = pending.result(timeout=2)
        finally:
            for connection in held:
                connection.close()
    assert result['cache_hit'] and len(result['bars']) >= 3


def test_native_capacity_policy_never_checks_out_inside_snapshot(provider_pg, monkeypatch):
    from alerts.chart_query import DataQuery
    from test_provider_cache import seed
    _, engine = provider_pg
    # Use the same private test schema with only one connection available.
    with engine.connect() as db:
        schema = db.scalar(text("SELECT current_schema()"))
    single = create_engine(engine.url, connect_args={"options": f"-csearch_path={schema}"},
                           pool_size=1, max_overflow=0, pool_timeout=0.2)
    monkeypatch.setattr(storage, "Session", sessionmaker(single, expire_on_commit=False))
    try:
        seed(META, 'M5', 100000, page(90000, 100000))
        monkeypatch.setattr(upstream, 'metadata', lambda _: META)
        monkeypatch.setattr(upstream, 'native_page', lambda *a, **k: pytest.fail('cached demand'))
        result = cache.data(DataQuery(instrument=META['id'], series_kind='provider', timeframe='M5',
            before=100000, countBack=3, native_history={'chart_count':1,'focused':True}))
        assert result['cache_hit'] and len(result['bars']) >= 3
    finally:
        single.dispose()


def test_expired_pool_waiter_executes_no_provider_statement(provider_pg):
    from sqlalchemy import event
    from test_provider_cache import seed
    factory, engine = provider_pg
    key = seed(META, 'M5', 10000, page(1000, 10000))
    held = [engine.connect(), engine.connect()]
    started = threading.Event()
    statements = []
    def observed(conn, cursor, statement, params, context, many):
        statements.append(statement)
    event.listen(engine, 'before_cursor_execute', observed)
    def waiter():
        token = cache.DEADLINE.set(time.monotonic() + 0.1)
        try:
            started.set()
            return cache.snapshot(key, 10000, 5)
        finally:
            cache.DEADLINE.reset(token)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(waiter)
            assert started.wait(1)
            time.sleep(0.2)
            held.pop().close()
            with pytest.raises(TimeoutError):
                pending.result(timeout=2)
        assert statements == [], 'expired acquisition must release without provider SQL'
    finally:
        for connection in held:
            connection.close()
        event.remove(engine, 'before_cursor_execute', observed)


def test_yahoo_catalog_additive_migration_upgrade_and_downgrade(provider_pg):
    _, engine = provider_pg
    module_path = Path(__file__).parents[2] / "migrations/versions/q18_yahoo_catalog.py"
    spec = importlib.util.spec_from_file_location("yahoo_catalog_migration", module_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with engine.begin() as connection:
        connection.execute(text('ALTER TABLE market_instrument_catalog DROP COLUMN metadata_json'))
        connection.execute(text("INSERT INTO market_instrument_catalog "
            "(id, source, symbol, label, asset_type, precision, calendar, updated_at, available) "
            "VALUES ('existing', 'oanda', 'EUR_USD', 'existing label', 'CURRENCY', 5, 'ny17', 0, true)"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
        assert connection.scalar(text("SELECT metadata_json FROM market_instrument_catalog WHERE id='existing'")) == {}
        assert connection.scalar(text("SELECT label FROM market_instrument_catalog WHERE id='existing'")) == 'existing label'
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
        assert 'metadata_json' not in {c['name'] for c in inspect(connection).get_columns('market_instrument_catalog')}
        assert connection.scalar(text("SELECT count(*) FROM market_instrument_catalog")) == 1


def test_concurrent_yahoo_catalog_initialization_is_idempotent(provider_pg, monkeypatch):
    from alerts import yahoo_catalog
    from alerts.config import settings
    from alerts.provider_yahoo import stable_id
    from alerts.storage import MarketCatalog
    from alerts.yahoo_aliases import ALIASES
    from sqlalchemy.orm import Session

    factory, _ = provider_pg
    monkeypatch.setattr(settings, "yahoo_enabled", True)
    first = stable_id(next(iter(ALIASES)))
    ready = threading.Barrier(2)
    original_get = Session.get

    def simultaneous_first_read(db, entity, ident, **kwargs):
        result = original_get(db, entity, ident, **kwargs)
        if entity is MarketCatalog and ident == first and result is None:
            ready.wait(timeout=5)
        return result

    monkeypatch.setattr(Session, "get", simultaneous_first_read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(yahoo_catalog.seed) for _ in range(2)]
        for request in requests:
            request.result(timeout=10)
    with factory.begin() as db:
        rows = list(db.scalars(select(MarketCatalog)))
        assert {row.symbol for row in rows} == set(ALIASES)
        db.get(MarketCatalog, first).metadata_json = {"verified": True}
    yahoo_catalog.seed()
    with factory.begin() as db:
        assert db.scalar(select(func.count()).select_from(MarketCatalog)) == len(ALIASES)
        assert db.get(MarketCatalog, first).metadata_json == {"verified": True}


def test_small_native_demand_materializes_bounded_rows_in_large_pg_cache(provider_pg, monkeypatch):
    from alerts.chart_query import DataQuery
    from alerts.config import settings
    _, engine = provider_pg
    monkeypatch.setattr(settings, 'native_history_max_bars', 80000)
    monkeypatch.setattr(upstream, 'metadata', lambda _: META)
    key = cache.ensure(META, 'M5')
    for before in range(4000000, 60000001, 4000000):
        lease = cache.claim(key)
        cache.commit_page(key, lease, page(before - 4000000, before), before, cache.now_ms())
        cache.release(key, lease)
    # Capture the payload SELECT's explicit limit, not merely response size.
    statements = []
    def observe(conn, cursor, statement, parameters, context, executemany):
        if 'provider_bars.payload' in statement:
            statements.append((statement, parameters))
    event.listen(engine, 'before_cursor_execute', observe)
    try:
        result = cache.data(DataQuery(instrument=META['id'], series_kind='provider',
            timeframe='M5', before=60000000, countBack=20, limit=20,
            native_history={'chart_count': 4}))
    finally:
        event.remove(engine, 'before_cursor_execute', observe)
    assert result['cache_hit'] and result['mandatory_count'] == 20
    assert len(result['bars']) < 4000
    assert statements and all('LIMIT' in sql for sql, _ in statements)
    assert all(p['param_1'] < 4000 for _, p in statements if 'param_1' in p)


def test_frozen_snapshot_does_not_lock_source_and_compute_holds_no_connection(provider_pg, monkeypatch):
    from alerts import provider_indicator_inputs as engine
    from alerts.chart_query import DataQuery
    from test_provider_cache import seed

    factory, pg = provider_pg
    key = seed(META, 'M1', 1000000, page(0, 1000000, boundary=True))
    body = DataQuery(instrument=META['id'], series_kind='provider', timeframe='M1',
                     before=1000000, limit=200, indicators=[{'name': 'EMA', 'params': {'period': 10}}])
    with cache.snapshot_transaction(key, 1000000, 200) as (db, visible):
        visible['dataset_id'] = key
        frozen = engine.freeze(db, visible, body, 2000)
        with factory.begin() as writer:
            writer.scalar(select(ProviderDataset).where(ProviderDataset.id == key).with_for_update(nowait=True))
    assert pg.pool.checkedout() == 0
    original = engine.IndicatorState.step
    def step(self, row, **kwargs):
        assert pg.pool.checkedout() == 0, 'numerical calculation must run after connection checkin'
        return original(self, row, **kwargs)
    monkeypatch.setattr(engine.IndicatorState, 'step', step)
    engine.compute(frozen, META, META['id'], body.indicators[0], first=0, provisional=True)
    assert pg.pool.checkedout() == 0


def test_provider_snapshot_survives_cross_process_tail_revision(provider_pg, monkeypatch):
    from alerts import provider_indicator_inputs as engine
    from alerts.chart_query import DataQuery
    from test_provider_cache import seed

    _, pg = provider_pg
    monkeypatch.setattr(upstream, 'metadata', lambda _: META)
    seed(META, 'M1', 1000000, page(0, 1000000, boundary=True))
    body = DataQuery(instrument=META['id'], series_kind='provider', timeframe='M1',
                     before=1000000, limit=200)
    prices = cache.data(body)
    seed(META, 'M1', 1001000, page(999000, 1001000, close='2.8'))
    engine._INPUTS.clear()
    engine._RESULTS.clear()
    result = cache.data(body.model_copy(update={'indicators': [{'name': 'EMA', 'params': {}}],
        'provider_snapshot_id': prices['provider_snapshot_id']}))
    assert result['bars'] == prices['bars']
    assert result['cache_revision'] == prices['cache_revision']
    assert pg.pool.checkedout() == 0
