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
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.orm import sessionmaker
from test_trading_commands import approved, intent, snapshot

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


def test_mobile_state_read_does_not_wait_for_bridge_account_lock(pg, monkeypatch):
    """The plan tab's broker snapshot read must remain available during bridge persistence."""
    from time import perf_counter, sleep

    from alerts import storage
    from alerts.trading.api import router
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    engine, factory = pg
    ident, _ = seed(engine, factory)
    with factory.begin() as db:
        db.add(m.Grant(account_id=ident, agent_id="mobile-session", write=True))
    monkeypatch.setattr(storage, "Session", factory)
    app = FastAPI()
    app.include_router(router(lambda: None))
    client = TestClient(app, base_url="https://testserver")

    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with factory.begin() as bridge_writer:
            service.account(bridge_writer, ident)
            start = perf_counter()
            request = executor.submit(client.get, "/api/trading/state", params={"account_id": ident})
            deadline = start + 0.45
            while not request.done() and perf_counter() < deadline:
                sleep(0.01)
            finished_while_locked = request.done()
            elapsed_ms = (perf_counter() - start) * 1000
        response = request.result(timeout=1)
        assert response.status_code == 200, response.text
        assert finished_while_locked, "mobile state waited for the bridge's account lock"
        assert elapsed_ms < 450
    finally:
        executor.shutdown(wait=True)


def test_database_only_plan_writes_do_not_wait_for_bridge_account_lock(pg):
    from time import perf_counter, sleep

    from alerts.storage import now_ms
    from alerts.trading import schemas as s

    engine, factory = pg
    ident, _ = seed(engine, factory)
    spec = {"title": "Bridge-independent draft", "expires_at": now_ms() + 60_000,
            "max_account_risk_usd": "400", "steps": [{"id": "entry", "intent": intent()}]}
    create = s.SavePlan(account_id=ident, expected_version=0, idempotency_key="unlocked-create", spec=spec)
    executor = ThreadPoolExecutor(max_workers=1)

    def write(operation, query, name=None):
        with factory.begin() as db:
            acct = service.account_unlocked(db, ident, write=True, allow_unknown=True)
            return service.idempotent(db, acct, query, operation, operation_name=name)

    try:
        with factory.begin() as bridge_writer:
            service.account(bridge_writer, ident)
            start = perf_counter()
            request = executor.submit(write, service.save_plan, create, "save_plan")
            deadline = start + 0.45
            while not request.done() and perf_counter() < deadline:
                sleep(0.01)
            assert request.done(), "draft creation waited for the bridge's account lock"
            draft = request.result(timeout=1)

            update = s.SavePlan(account_id=ident, plan_id=draft["id"], expected_version=draft["version"],
                idempotency_key="unlocked-edit", spec=spec)
            start = perf_counter()
            request = executor.submit(write, service.save_draft_plan, update, "save_plan")
            deadline = start + 0.45
            while not request.done() and perf_counter() < deadline:
                sleep(0.01)
            assert request.done(), "draft editing waited for the bridge's account lock"
            edited = request.result(timeout=1)

            archive = s.ControlPlan(account_id=ident, plan_id=draft["id"], version=edited["version"],
                control="archive", idempotency_key="unlocked-archive")
            start = perf_counter()
            request = executor.submit(write, service.control_plan_archive, archive, "control_plan")
            deadline = start + 0.45
            while not request.done() and perf_counter() < deadline:
                sleep(0.01)
            assert request.done(), "draft archive waited for the bridge's account lock"
            assert request.result(timeout=1)["state"] == "archived"
    finally:
        executor.shutdown(wait=True)


def test_concurrent_unlocked_plan_create_is_idempotent(pg):
    from alerts.storage import now_ms
    from alerts.trading import schemas as s

    engine, factory = pg
    ident, _ = seed(engine, factory)
    query = s.SavePlan(account_id=ident, expected_version=0, idempotency_key="same-draft-request",
        spec={"title": "Concurrent draft", "expires_at": now_ms() + 60_000,
              "max_account_risk_usd": "400", "steps": [{"id": "entry", "intent": intent()}]})
    barrier = threading.Barrier(4)

    def create(_):
        barrier.wait(timeout=10)
        with factory.begin() as db:
            acct = service.account_unlocked(db, ident, write=True, allow_unknown=True)
            return service.idempotent(db, acct, query, service.save_plan)

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(create, range(4)))
    assert all(result == results[0] for result in results)
    with factory.begin() as db:
        # ``seed`` creates one approved plan in addition to the single draft.
        assert db.scalar(select(func.count()).select_from(m.Plan).where(m.Plan.account_id == ident)) == 2
        assert db.scalar(select(func.count()).select_from(m.Request).where(
            m.Request.account_id == ident, m.Request.key == query.idempotency_key)) == 1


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
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "bk72_oms_validation"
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


def test_v23_upgrade_and_application_rollback_preserve_legacy_evidence(pg):
    from alerts.trading.domain import digest, order_hash
    from alerts.trading.schemas import PlanSpec
    from test_trading_revisions import spec, steps

    engine, factory = pg
    config = Config("alembic.ini")
    command.upgrade(config, "bk66_oms_plan_history_merge")
    cases = ["instant", "rolling", "protect_pending", "break_even", "partial", "attached", "unknown", "archived"]
    snap = snapshot()
    with factory.begin() as db:
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("compat"),
            enabled=True, snapshot=snap.model_dump(), generation=1, observed_at=snap.captured_at, sequence=1)
        db.add(acct)
        db.flush()
        aid = acct.id
        for pid in cases:
            entry, protect, _, half = steps()
            for step in (entry, protect, half):
                step.pop("module")
            order = dict(ticket=pid, symbol="EURUSD", lots="0.10", order_type="sell", open_price="1.10000",
                         sl="1.10300", tp="1.08000", broker_time="mock-native", status="position")
            if pid in {"instant","archived"}:
                order["broker_time"] = "2026.12.01 12:00:00"
            body = dict(spec(), title=pid, steps=[entry])
            evidence = {}
            if pid in {"rolling", "protect_pending"}:
                entry["condition"] = dict(kind="candle_capture", source="candle_capture_v1",
                    capture=dict(composite_id="fixture", revision_id="fixture", calendar="utc",
                                 timeframe="H4", max_chase_atr="0.1"))
                entry["intent"].update(entry_policy="candle_capture_v1", sizing="risk_budget_usd_v1",
                    price=None, tp=None, sl=None, order_type="sell_stop")
                if pid == "rolling":
                    order.update(status="pending", order_type="sell_stop")
                evidence.update(ticket=pid, status="pending" if pid == "rolling" else "filled",
                                filled=pid == "protect_pending", trigger_bar_start=1_800_000_000_000)
            elif pid in {"partial", "break_even"}:
                body["steps"].append(half if pid == "partial" else protect)
            elif pid == "attached":
                body["attached"] = dict(ticket=pid, symbol="EURUSD", expected_order_hash=order_hash(order))
                protect.pop("after")
                protect["intent"]["position_step"] = "holding"
                body["steps"] = [protect]
                evidence.update(anchor=order, filled=True, ticket=pid, status="managing")
            PlanSpec.model_validate(body)
            db.add(m.Plan(id=pid, account_id=aid, version=1, approved_version=1,
                          state="archived" if pid == "archived" else "active"))
            db.flush()
            db.add(m.Revision(plan_id=pid, version=1, account_id=aid, spec=body, digest=digest(body),
                              approved_at=snap.captured_at))
            db.flush()
            if evidence:
                db.add(m.ConditionState(plan_id=pid, version=1, step_id="holding" if pid == "attached" else "entry",
                                        evidence=evidence))
            if pid != "attached":
                db.add(m.Command(account_id=aid, plan_id=pid, version=1, step_id="entry", request_id=pid,
                    state="unknown" if pid == "unknown" else "succeeded", payload=entry["intent"],
                    intent_hash=digest(entry), expires_at=body["expires_at"],
                    result=None if pid == "unknown" else {"order": order}))
            if pid in {"partial", "break_even"}:
                action = body["steps"][1]
                result = {"order": {**order, "sl": "1.10000"}}
                if pid == "partial":
                    result = dict(order={**order, "lots":"0.05", "status":"closed"}, closed_lots="0.05",
                                  remaining_order={**order, "lots":"0.05"}, remaining_ticket=pid)
                db.add(m.Command(account_id=aid, plan_id=pid, version=1, step_id=action["id"], request_id=pid+"-2",
                    state="succeeded", payload={**action["intent"], "ticket":pid, "lots":"0.05"},
                    intent_hash=digest(action), expires_at=body["expires_at"], result=result))

    def evidence_hash():
        with engine.begin() as conn:
            return {table: conn.scalar(text(f"SELECT md5(string_agg(t::text,',' ORDER BY t::text)) FROM {table} t"))
                    for table in ("trading_accounts", "trading_plans", "trading_revisions", "trading_commands",
                                  "trading_events", "trading_condition_states")}

    original = evidence_hash()
    command.upgrade(config, "head")
    with factory.begin() as db:
        acct = service.account(db, aid)
        for pid in cases:
            plan = service.plan(db, acct, pid)
            view = service.plan_view(db, plan)
            assert view["digest"] == digest(view["spec"])
            assert view["approved_spec"] == view["spec"]
            service.preview(db, acct, plan)
        assert not db.scalar(select(m.RuleRun.id))
        assert not db.scalar(select(m.Assignment.plan_id))
    assert evidence_hash() == original
    from scripts.oms_history_links import audit

    with factory.begin() as db:
        result = audit(db, aid)
        assert result["plans"] == 8 and result["pending"] == 1 and len(result["candidates"]) == 2
        assert not db.scalar(select(m.PlanOrderReference))
    cursor = None
    while True:
        with factory.begin() as db:
            cursor = audit(db, aid, after=cursor, limit=1, apply=True)["next"]
        if not cursor:
            break
    with factory.begin() as db:
        assert audit(db, aid, apply=True)["inserted"] == 0
        assert set(db.scalars(select(m.PlanOrderReference.plan_id))) == {"instant","archived"}
        assert not db.scalar(select(m.Assignment)) and not db.scalar(select(m.Position))
    assert evidence_hash() == original
    # Simulate failure before committing a new manager. Old readers retain all facts.
    with factory() as db:
        db.add(m.TradingGroup(account_id=aid, symbol="EURUSD", direction="sell"))
        db.flush()
        db.rollback()
    with factory.begin() as db:
        assert not db.scalar(select(m.TradingGroup.id))
        assert len(list(db.scalars(select(m.Plan)))) == len(cases)
    assert evidence_hash() == original

    from alerts.capabilities.context import CapabilityError
    from alerts.trading import positions
    from alerts.trading import schemas as s
    from conftest import trading_heartbeats
    from test_trading_handoff import external_spec, prepare

    trading_heartbeats(factory)
    with factory.begin() as db:
        acct = service.account(db, aid)
        fresh = snapshot()
        order = db.get(m.ConditionState, ("attached", 1, "holding")).evidence["anchor"]
        acct.snapshot = {**fresh.model_dump(), "orders":[order]}
        acct.observed_at = fresh.captured_at
        db.scalar(select(m.Command).where(m.Command.plan_id=="unknown")).state = "rejected"
        db.flush()
        assert not positions.list_positions(db, acct, s.PositionQuery(account_id=aid,available=True))["items"]
        from alerts.trading.manual import impact
        direct = steps()[1]
        direct.pop("after")
        direct["intent"].pop("position_step")
        direct["intent"].pop("sl_policy")
        direct["intent"].update(ticket=order["ticket"],expected_order_hash=order_hash(order),sl="1.10200")
        with pytest.raises(CapabilityError) as blocked:
            impact(db,acct,s.Step.model_validate(direct))
        assert blocked.value.code=="MANAGEMENT_CONFLICT"
        spec_b = external_spec([order])
        draft = service.save_plan(db,acct,s.SavePlan(account_id=aid,expected_version=0,
            idempotency_key="conflict",spec=spec_b))
        assert "MANAGEMENT_CONFLICT" in service.preview(db,acct,db.get(m.Plan,draft["id"]))["issues"]
        def control(value):
            return service.control_plan(db,acct,s.ControlPlan(account_id=aid,plan_id="attached",
                version=1,control=value,idempotency_key=value))
        control("stop_management")
        db.flush()
        service.apply_plan(db,acct,prepare(db,acct,spec_b))
        with pytest.raises(CapabilityError) as conflict:
            control("activate")
        assert conflict.value.code=="MANAGEMENT_CONFLICT"


def test_competing_position_transfers(pg, tmp_path, monkeypatch):
    from alerts.capabilities.context import CapabilityError
    from alerts.trading import positions
    from alerts.trading.schemas import PositionQuery
    from conftest import trading_heartbeats
    from test_trading_handoff import handoff, prepare, transfer_spec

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
    first, second = handoff(factory, aid, terminal)
    terminal.close()
    with factory.begin() as db:
        acct = service.account(db, aid)
        item, = positions.list_positions(db, acct, PositionQuery(account_id=aid))["items"]
        proposals = [prepare(db, acct, transfer_spec(item)) for _ in range(2)]
    # Abort after the old interval was closed and flushed, before commit.
    original_event = service.event

    def interrupt(db, acct, kind, *args, **kwargs):
        if kind == "position_transferred":
            db.flush()
            assert not db.scalar(select(m.Assignment).where(m.Assignment.plan_id == second.plan_id,
                                                           m.Assignment.ended_at.is_(None)))
            raise RuntimeError("interrupt transfer")
        return original_event(db, acct, kind, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(service, "event", interrupt)
        with pytest.raises(RuntimeError, match="interrupt transfer"), factory.begin() as db:
            service.idempotent(db, service.account(db, aid), proposals[0], service.apply_plan)
    with factory.begin() as db:
        owner, = db.scalars(select(m.Assignment).where(m.Assignment.ended_at.is_(None)))
        assert owner.plan_id == second.plan_id and owner.generation == 3
        assert db.get(m.Plan, second.plan_id).state == "active"
    barrier = threading.Barrier(2)

    def apply(q):
        barrier.wait(timeout=10)
        try:
            with factory.begin() as db:
                return service.idempotent(db, service.account(db, aid), q, service.apply_plan)["id"]
        except CapabilityError as error:
            assert error.code == "REVIEW_CHANGED"
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(apply, proposals))
    assert results.count(None) == 1
    with factory.begin() as db:
        owner, = db.scalars(select(m.Assignment).where(m.Assignment.ended_at.is_(None)))
        assert owner.generation == 4 and owner.plan_id in results
        winner = next(q for q in proposals if q.plan_id == owner.plan_id)
        replay = service.idempotent(db, service.account(db, aid), winner, service.apply_plan)
        assert replay["id"] == owner.plan_id
        assert len(list(db.scalars(select(m.Assignment)))) == 4
        assert all(db.get(m.Plan, q.plan_id).state == "transferred" for q in (first, second))
        assert len(list(db.scalars(select(m.Command)))) == 2


def test_account_scoped_evidence_after_bk68(pg):
    from sqlalchemy.exc import IntegrityError

    engine,factory=pg
    cfg=Config("alembic.ini")
    command.upgrade(cfg,"bk68_oms_templates")
    # Historical revisions use current ORM tables on a fresh install. Recreate
    # the constraint layout of an already deployed bk68 database.
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE trading_position_orders DROP CONSTRAINT IF EXISTS fk_position_orders_command_account"))
        conn.execute(text("ALTER TABLE trading_position_orders DROP CONSTRAINT IF EXISTS fk_position_orders_archive_account"))
        conn.execute(text("ALTER TABLE trading_rule_runs DROP CONSTRAINT IF EXISTS fk_rule_runs_command_account"))
        conn.execute(text("ALTER TABLE trading_commands DROP CONSTRAINT IF EXISTS uq_trading_commands_account_id"))
        conn.execute(text("ALTER TABLE trading_archive_orders DROP CONSTRAINT IF EXISTS uq_trading_archive_orders_account_id"))
    with factory.begin() as db:
        for aid in ("a","b"):
            db.add(m.Account(id=aid,identity={"login":aid},token_hash=bridge.digest_token(aid),snapshot={}))
            db.flush()
            db.add(m.Plan(id=aid,account_id=aid,state="active",version=1,approved_version=1))
            db.flush()
            db.add(m.Revision(account_id=aid,plan_id=aid,version=1,spec={},digest="a"*64))
            db.flush()
        db.add(m.TradingGroup(id="g",account_id="a",symbol="EURUSD",direction="sell"))
        db.flush()
        db.add(m.Position(id="p",account_id="a",group_id="g",ticket="1",anchor={},origin_key="o",remaining_lots="1"))
        db.add(m.Command(id="cmd",plan_id="b",account_id="b",version=1,step_id="entry",state="succeeded",
                         request_id="q",expires_at=0,intent_hash="a"*64,payload={}))
        db.add(m.ArchiveOrder(id="arch",account_id="b",ticket="1",kind="closed",symbol="EURUSD",facts={}))
    command.upgrade(cfg,"head")
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "bk72_oms_validation"
    for field,model in [
        ("fk_position_orders_command_account",m.PositionOrder(account_id="a",position_id="p",command_id="cmd",
            ticket="1",symbol="EURUSD",facts={})),
        ("fk_position_orders_archive_account",m.PositionOrder(account_id="a",position_id="p",archive_id="arch",
            ticket="1",symbol="EURUSD",facts={})),
        ("fk_rule_runs_command_account",m.RuleRun(account_id="a",plan_id="a",version=1,original_version=1,
            rule_id="r",target_id="a",command_id="cmd")),
    ]:
        with pytest.raises(IntegrityError) as exc, factory.begin() as db:
            db.add(model)
            db.flush()
        assert exc.value.orig.diag.constraint_name==field


def test_bk68_repairs_missing_pending_fill_and_remainder_links(pg):
    from alerts.trading import positions
    from alerts.trading.handoff import verified_order

    _, factory = pg
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "bk68_oms_templates")
    pending = dict(ticket="1", symbol="EURUSD", order_type="sell_stop", lots="0.10",
        open_price="1.10000", sl="1.10400", tp="0", status="pending", broker_time="2026.12.15 10:00:00")
    fill = dict(pending, order_type="sell", status="position", broker_time="2026.12.15 10:10:00")
    remainder = dict(fill, ticket="2", lots="0.05")
    with factory.begin() as db:
        acct = m.Account(id="legacy",identity={"login":"demo"},token_hash=bridge.digest_token("demo"),
            snapshot={"orders":[remainder], "history":[]})
        db.add(acct)
        db.flush()
        db.add(m.Plan(id="legacy",account_id=acct.id,state="active",version=1,approved_version=1))
        db.flush()
        db.add(m.Revision(account_id=acct.id,plan_id="legacy",version=1,spec={},digest="a"*64))
        db.add(m.TradingGroup(id="old-group",account_id=acct.id,symbol="EURUSD",direction="sell"))
        db.flush()
        for key,action,result in [
            ("open","open",{"order":pending}),
            ("reduce","close",{"closed_lots":"0.05","remaining_ticket":"2","remaining_order":remainder}),
            ("modify","modify",{"order":remainder}),
        ]:
            db.add(m.Command(id=key,plan_id="legacy",account_id=acct.id,version=1,step_id=key,
                state="succeeded",request_id=key,expires_at=0,intent_hash="a"*64,
                payload={"action":action,"ticket":"1","lots":"0.05"},result=result))
        db.flush()
        db.add(m.Event(account_id=acct.id,plan_id="legacy",command_id="open",source_key="fill:open",
            kind="broker_entry_filled",payload={"order":fill}))
        db.add(m.Position(id="old-position",account_id=acct.id,source_plan_id="legacy",group_id="old-group",
            ticket="2",anchor=fill,origin_key="open",remaining_lots="0.05"))
        db.flush()
        db.add(m.PositionOrder(account_id=acct.id,position_id="old-position",command_id="modify",
            ticket="2",symbol="EURUSD",opened=remainder["broker_time"],facts={"action":"modify","order":remainder}))
    command.upgrade(cfg,"head")
    with factory.begin() as db:
        acct = db.get(m.Account, "legacy")
        for _ in range(2):
            positions.restore_missing_legacy_links(db,acct)
        assert set(db.scalars(select(m.PositionOrder.command_id))) == {"open","reduce","modify"}
        assert verified_order(db,acct,db.get(m.Position,"old-position"))["ticket"] == "2"


def test_deferred_approval_and_worker_dispatch_are_serialized(pg):
    from alerts.trading import management
    from conftest import trading_heartbeats
    from test_trading_entry_modes import pending_spec, prepare_deferred, start_deferred

    engine, factory = pg
    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    snap = snapshot()
    with factory.begin() as db:
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("prepared-fixture"),
                         enabled=True, snapshot={**snap.model_dump(), "ea_online": False},
                         observed_at=snap.captured_at, generation=1, sequence=1)
        db.add(acct)
        db.flush()
        aid = acct.id
        approved_plan = prepare_deferred(db, acct, pending_spec())
    with factory.begin() as db:
        acct = service.account(db, aid)
        assert approved_plan["entry_preparation"]["started_at"] is None
        assert not db.scalar(select(m.Command.id))
        start_deferred(db, acct, approved_plan)
        acct.snapshot = snap.model_dump()

    gate = threading.Barrier(2)

    def tick_and_dispatch():
        gate.wait(timeout=10)
        with factory.begin() as db:
            acct = service.account(db, aid)
            management.tick(db, acct)
            return bridge.dispatch(db, acct, 1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        frames = list(pool.map(lambda _: tick_and_dispatch(), range(2)))
    assert sum(frame is not None for frame in frames) == 1
    with factory() as db:
        cmd, = db.scalars(select(m.Command)).all()
        assert cmd.plan_id == approved_plan["id"] and cmd.state == "dispatched"
        assert cmd.generation == 1


def test_two_workers_compete_for_last_portion(pg, monkeypatch):
    from alerts import history_retention
    from alerts.trading import market_basis, portions
    from alerts.trading.schemas import PlanSpec
    from conftest import trading_heartbeats
    from test_trading_managed_exit import action, install, position

    engine, factory = pg
    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    steps = [dict(id=f"exit{i}", module="exit", portions=3, trigger="p0", targets=["p0"],
                  exit_scope="selected_positions", condition=dict(kind="at_or_above",source="mt4_r_v1",threshold=str(i)),
                  intent=action("p0",action="close")) for i in range(1,6)]
    snap = snapshot()
    with factory.begin() as db:
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("fixture"),
                         enabled=True, snapshot=snap.model_dump(), observed_at=snap.captured_at,
                         generation=1, sequence=1)
        db.add(acct)
        db.flush()
        aid = acct.id
        _, query = install(db, acct, [position("10","0.30")], steps)
        plan = service.plan(db,acct,query.plan_id)
        rev = db.get(m.Revision,(plan.id,1))
        spec = PlanSpec.model_validate(rev.spec)
        at = rev.approved_at
        portions.reserve(db,acct,plan,spec,[(s,{"observed_at":at}) for s in spec.steps[:2]],at)
    barrier = threading.Barrier(2)
    def compete(index):
        with factory.begin() as db:
            barrier.wait(timeout=10)
            acct = service.account(db,aid)
            plan = service.plan(db,acct,query.plan_id)
            portions.reserve(db,acct,plan,spec,[(spec.steps[index],{"observed_at":at})],at)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(compete,[2,3]))
    with factory.begin() as db:
        assert sorted(e.payload["number"] for e in db.scalars(select(m.Event).where(
            m.Event.kind=="portion_reserved"))) == [1,2,3]


def test_shared_portion_restart_and_journal_recovery(pg,monkeypatch,tmp_path):
    from decimal import Decimal

    from alerts import history_retention
    from alerts.trading import management, market_basis, portions
    from alerts.trading.schemas import PlanSpec, Receipt, Snapshot
    from conftest import trading_heartbeats
    from test_trading_managed_exit import action, install, position, quote

    from adapters.mt4.agent.mock import MockTerminal

    engine, factory = pg
    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    steps = [dict(id=f"exit{i}",module="exit",portions=3,trigger="p0",targets=["p0","p1"],
                  exit_scope="selected_positions",condition=dict(kind="at_or_above",source="mt4_r_v1",threshold=str(i)),
                  intent=action("p0",action="close")) for i in range(1,6)]
    snap=snapshot()
    with factory.begin() as db:
        acct=m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("fixture"),
                       enabled=True,snapshot=snap.model_dump(),observed_at=snap.captured_at,generation=1,sequence=1)
        db.add(acct)
        db.flush()
        aid=acct.id
        initial,q=install(db,acct,[position("10","0.30"),position("20","0.40")],steps)
        plan=db.get(m.Plan,q.plan_id)
        spec=PlanSpec.model_validate(db.get(m.Revision,(plan.id,1)).spec)
        quote(acct,"1.09000")
        portions.collect(db,acct,plan,spec,acct.snapshot["quotes"]["EURUSD"]["observed_at"])
        assert db.scalar(select(func.count()).select_from(m.Event).where(m.Event.kind=="portion_reserved"))==3
        assert not db.scalar(select(m.Command.id))
    sent=set()
    terminal_path=tmp_path/"journal.db"
    for index in range(6):
        engine.dispose()
        with factory.begin() as db:
            acct=service.account(db,aid)
            management.tick(db,acct)
        engine.dispose()
        with factory.begin() as db:
            acct=service.account(db,aid)
            management.tick(db,acct)
            frame=bridge.dispatch(db,acct,1)
            assert frame and frame["command_id"] not in sent
            sent.add(frame["command_id"])
        terminal=MockTerminal(terminal_path,initial)
        terminal.execute(frame)
        terminal.close()
        engine.dispose()
        with factory.begin() as db:
            acct=service.account(db,aid)
            if index==1:
                bridge.receipt(db,acct,1,Receipt(command_id=frame["command_id"],state="unknown",evidence={}))
            management.tick(db,acct)
            assert not bridge.dispatch(db,acct,1)
        terminal=MockTerminal(terminal_path,initial)
        receipt=Receipt.model_validate(terminal.query(frame["command_id"]))
        with factory.begin() as db:
            acct=service.account(db,aid)
            bridge.receipt(db,acct,1,receipt)
        engine.dispose()
        with factory.begin() as db:
            acct=service.account(db,aid)
            bridge.receipt(db,acct,1,receipt)
            management.tick(db,acct)
            assert not bridge.dispatch(db,acct,1)
            fresh=terminal.snapshot()
            fresh["sequence"]=acct.sequence+1
            bridge.sync(db,acct,1,Snapshot.model_validate(fresh))
        terminal.close()
    engine.dispose()
    with factory.begin() as db:
        acct=service.account(db,aid)
        management.tick(db,acct)
        assert not bridge.dispatch(db,acct,1)
        assert set(db.scalars(select(m.Command.id)))==sent
        rules=service.plan_view(db,db.get(m.Plan,q.plan_id))["rules"]
        assert [r["state"] for r in rules]==["completed"]*3+["skipped"]*2
        assert [Decimal(r["portion"]["progress"]["confirmed"]) for r in rules[:3]]==[
            Decimal(".23"),Decimal(".23"),Decimal(".24")]

def test_concurrent_portion_reapproval(pg,monkeypatch,tmp_path):
    from decimal import Decimal

    from alerts import history_retention
    from alerts.trading import management, market_basis, portion_retry
    from alerts.trading.schemas import RetryApproval, RetryReview
    from conftest import trading_heartbeats
    from test_trading_managed_exit import action, install, position, quote
    from test_trading_management import roundtrip

    from adapters.mt4.agent.mock import MockTerminal

    engine,factory=pg
    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    monkeypatch.setattr(history_retention,"lock_reference_values",lambda *a,**k:None)
    monkeypatch.setattr(market_basis,"sources",lambda *args: {
        "EURUSD":dict(composite_id="mt4-btc:test",revision_id="rev",calendar="utc0")})
    monkeypatch.setattr(market_basis,"reference_quote",lambda db,a,s,b,t:a.snapshot["quotes"][s])
    snap=snapshot()
    with factory.begin() as db:
        acct=m.Account(identity=snap.identity.model_dump(),token_hash=bridge.digest_token("fixture"),
                       enabled=True,snapshot=snap.model_dump(),observed_at=snap.captured_at,generation=1,sequence=1)
        db.add(acct)
        db.flush()
        aid=acct.id
        step=dict(id="part",module="exit",portions=3,trigger="p0",targets=["p0","p1"],exit_window_seconds=30,
                  exit_scope="selected_positions",condition=dict(kind="at_or_above",source="mt4_r_v1",threshold="1"),
                  intent=action("p0",action="close"))
        initial,q=install(db,acct,[position("10","0.30"),position("20","0.40")],[step])
        quote(acct,"1.09400")
        management.tick(db,acct)
    terminal=MockTerminal(tmp_path/"concurrent-retry.db",initial)
    a,_=roundtrip(factory,aid,terminal)
    with factory.begin() as db:
        acct=service.account(db,aid)
        management.tick(db,acct)
        cmd=db.scalar(select(m.Command).where(m.Command.state=="accepted"))
        cmd.state,cmd.generation,cmd.result="rejected",1,{"reason":"broker_rejected"}
        db.flush()
        management.tick(db,acct)
        req=RetryReview(account_id=aid,plan_id=q.plan_id,version=1,step_id="part",command_id=cmd.id)
        reviewed=portion_retry.review(db,acct,req)
        approval=RetryApproval(**req.model_dump(),idempotency_key="retry-race",
                               **{k:reviewed[k] for k in ("price","deadline","digest")})
    start=threading.Barrier(2)

    def submit(_):
        start.wait(timeout=10)
        with factory.begin() as db:
            return service.idempotent(db,service.account(db,aid,write=True),approval,portion_retry.approve_retry)

    with ThreadPoolExecutor(2) as workers:
        responses=list(workers.map(submit,range(2)))
    assert responses[0]==responses[1]
    engine.dispose()
    b,_=roundtrip(factory,aid,terminal)
    assert a["payload"]["ticket"]!=b["payload"]["ticket"]
    terminal.close()
    with factory.begin() as db:
        acct=service.account(db,aid)
        management.tick(db,acct)
        summary=service.plan_view(db,db.get(m.Plan,q.plan_id))["allocation"]
        assert summary["completed"]==1 and summary["verified"]
        assert Decimal(summary["confirmed"])==Decimal(".23")
        assert Decimal(summary["remaining"])==Decimal(".47")
        assert db.scalar(select(func.count()).select_from(m.Command))==3
        assert not bridge.dispatch(db,acct,1)


@pytest.mark.parametrize("groups,snapshot_first", [(1, False), (2, False), (2, True)])
def test_scale_workers_share_one_opportunity(pg,tmp_path,monkeypatch,groups,snapshot_first):
    from alerts import history_retention
    from alerts.storage import now_ms
    from alerts.trading import management, market_basis
    from alerts.trading import scale_engine as engine
    from conftest import trading_heartbeats
    from test_trading_revisions import quote
    from test_trading_scale import arm, bar

    from adapters.mt4.agent.mock import MockTerminal
    db_engine,factory=pg
    Base.metadata.create_all(db_engine)
    trading_heartbeats(factory)
    monkeypatch.setattr(history_retention,"lock_reference_values",lambda *a,**k:None)
    monkeypatch.setattr(market_basis,"sources",lambda *a:{"EURUSD":dict(composite_id="mt4-btc:test",revision_id="rev",calendar="utc0")})
    monkeypatch.setattr(market_basis,"reference_quote",lambda db,acct,*a:acct.snapshot["quotes"]["EURUSD"])
    snap=snapshot()
    with factory.begin() as db:
        acct=m.Account(identity=snap.identity.model_dump(),token_hash=bridge.digest_token("test-token"),enabled=True,
                       snapshot=snap.model_dump(),observed_at=now_ms(),generation=1,sequence=1)
        db.add(acct)
        db.flush()
        aid=acct.id
    if groups == 1:
        terminal=MockTerminal(tmp_path/"workers.db",snap.model_dump())
        plans=[arm(factory,aid,terminal)]
    else:
        from alerts.trading.domain import order_hash
        from test_trading_handoff import prepare
        from test_trading_managed_exit import position
        from test_trading_scale import step

        plans = []
        with factory.begin() as db:
            acct = service.account(db, aid)
            orders = [position(str(ticket), "0.01") for ticket in (10, 11)]
            acct.snapshot = dict(acct.snapshot, orders=orders)
            for order in orders:
                external = dict(ticket=order["ticket"], symbol="EURUSD", expected_order_hash=order_hash(order),
                                lots_basis="adoption", risk_basis="adoption")
                body = dict(title="Two groups", schema_version=2, external={"p1": external}, steps=[dict(step(), requires_break_even=False)],
                            max_account_risk_usd="86", group_budget_usd="80", max_adds=5,
                            expires_at=now_ms()+20*86400000, add_deadline=now_ms()+18*86400000)
                target = prepare(db, acct, body)
                service.apply_plan(db, acct, target)
                plans.append(target)
            terminal = MockTerminal(tmp_path/"workers.db", acct.snapshot)
    day=now_ms()-300
    monkeypatch.setattr(engine,"capture_period",lambda *a:(day,day+86400000))
    monkeypatch.setattr(engine,"prior",lambda *a:day-60000)
    monkeypatch.setattr(engine,"candle_capture_bar",lambda *a,**kw:dict(bar=bar(day-60000),atr="0.002"))
    with factory.begin() as db:
        for q in plans:
            db.add(m.ConditionState(plan_id=q.plan_id,version=q.version,step_id="pyramid",evidence={"since":day-1}))
    gate=threading.Barrier(2)
    def worker():
        gate.wait(timeout=5)
        with factory.begin() as db:
            acct=service.account(db,aid)
            quote(acct,"1.09700")
            management.tick(db,acct)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(worker) for _ in range(2)]
        for future in futures:
            future.result(timeout=10)
    with factory.begin() as db:
        ids = [q.plan_id for q in plans]
        assert len(list(db.scalars(select(m.Command).where(m.Command.plan_id.in_(ids))))) == 1
        assert len(list(db.scalars(select(m.RuleRun).where(m.RuleRun.plan_id.in_(ids))))) == 1
    if groups == 2:
        from alerts.trading import schemas as s
        from alerts.trading.group_risk import exposure

        with factory.begin() as db:
            acct = service.account(db, aid)
            assert exposure(acct, set(), now_ms())[0] == 10  # Two $3 stop risks plus two $2 commission reserves
            frame = bridge.dispatch(db, acct, 1)
        assert frame["payload"]["order_type"] == "sell_stop"
        receipt = s.Receipt.model_validate(terminal.execute(frame))

        def sync(db, acct):
            snap = terminal.snapshot()
            snap["sequence"] = acct.sequence + 1
            bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))

        reasons = set()
        for is_snapshot in (snapshot_first, not snapshot_first, True):
            with factory.begin() as db:
                acct = service.account(db, aid)
                if is_snapshot:
                    sync(db, acct)
                else:
                    bridge.receipt(db, acct, 1, receipt)
                quote(acct, "1.09700")
                management.tick(db, acct)
                assert len(list(db.scalars(select(m.Command)))) == 1
                reasons.update(engine.fact(db, db.get(m.Plan, pid), "pyramid").evidence.get("reason") for pid in ids)
        with factory.begin() as db:
            acct = service.account(db, aid)
            quote(acct, "1.09700")
            management.tick(db, acct)
            assert exposure(acct, set(), now_ms())[0] == 62  # $10 existing plus one $52 pending order
            assert "GROUP_RISK_LIMIT" in reasons, reasons
            assert len(list(db.scalars(select(m.Command)))) == 1
    terminal.close()


@pytest.mark.parametrize("cut", ["before_commit", "queued", "sent", "acknowledged"])
@pytest.mark.parametrize("action", ["open", "modify", "close", "cancel"])
def test_workflow_recover_original_command(pg, tmp_path, cut, action):
    """Lose the API/bridge process on each side of both durable commits."""
    from alerts.trading import schemas as s

    from adapters.mt4.agent.mock import MockTerminal

    engine, factory = pg
    aid, q = seed(engine, factory)
    if action != "open":
        from alerts.storage import now_ms
        from alerts.trading.domain import order_hash

        with factory.begin() as db:
            acct = service.account(db, aid)
            pending = action == "cancel"
            order = dict(ticket="42", symbol="EURUSD", lots="0.10", order_type="buy_limit" if pending else "buy",
                         open_price="1.09900" if pending else "1.10000", sl="1.09000", tp="1.12000",
                         status="pending" if pending else "position", broker_time="native",
                         commission="0", swap="0", profit="0")
            acct.snapshot = {**acct.snapshot, "orders": [order]}
            payload = dict(action=action, symbol="EURUSD", rule_version="v1", ticket="42",
                           expected_order_hash=order_hash(order), max_spread="0.001",
                           max_deviation="0.001", max_loss_usd="200")
            if action == "modify":
                payload["sl"] = "1.09500"
            if action == "close":
                payload["lots"] = "0.05"
            spec = dict(title="Recovery", expires_at=now_ms()+300000, max_account_risk_usd="400",
                        steps=[dict(id=action, intent=payload)])
            plan = service.idempotent(db, acct, s.SavePlan(account_id=aid, idempotency_key="recover",
                expected_version=0, spec=spec), service.save_plan)
            service.idempotent(db, acct, s.ApprovePlan(account_id=aid, plan_id=plan["id"], version=1,
                digest=plan["digest"], idempotency_key="approve-recover"), service.approve_plan)
            q = s.SubmitCommand(account_id=aid, plan_id=plan["id"], version=1, step_id=action,
                                idempotency_key="submit-recover")
    journal = tmp_path / "broker.db"
    with factory() as db:
        acct = service.account(db, aid)
        terminal = MockTerminal(journal, acct.snapshot)
        first = service.submit_command(db, acct, q)
        if cut != "before_commit":
            db.commit()
    engine.dispose()
    with factory.begin() as db:
        if cut == "before_commit":
            assert not db.get(m.Command, first["id"])
        accepted = service.submit_command(db, service.account(db, aid), q)
        if cut != "before_commit":
            assert first["id"] == accepted["id"]
    with factory.begin() as db:
        frame = bridge.dispatch(db, service.account(db, aid), 1)
        assert frame["command_id"] == accepted["id"]
    receipt = terminal.execute(frame)
    terminal.close()
    if cut != "sent":
        with factory.begin() as db:
            bridge.receipt(db, service.account(db, aid), 1, s.Receipt.model_validate(receipt))
    engine.dispose()
    terminal = MockTerminal(journal, {})
    try:
        with factory.begin() as db:
            acct = service.account(db, aid)
            acct.observed_at = 1
            generation = bridge.connect(db, acct, "fixture")
            assert bridge.dispatch(db, acct, generation) is None
            replay = terminal.query(accepted["id"])
            replay["evidence"]["journal_recovered"] = True
            bridge.receipt(db, acct, generation, s.Receipt.model_validate(replay))
            db.flush()
            snap = terminal.snapshot()
            snap["sequence"] = 1
            bridge.sync(db, acct, generation, s.Snapshot.model_validate(snap))
            result = service.submit_command(db, acct, q)
            assert result["id"] == accepted["id"] and result["state"] == "succeeded"
            assert db.query(m.Command).count() == 1
            assert len(snap["orders"]) == (0 if action == "cancel" else 1)
            if action == "modify":
                assert snap["orders"][0]["sl"] == "1.09500"
            if action == "close":
                assert snap["orders"][0]["lots"] == "0.05"
            assert bridge.dispatch(db, acct, generation) is None
            assert db.query(m.Event).filter_by(kind="command_dispatched").count() == 1
    finally:
        terminal.close()


def test_all_hours_draft_replay_and_review_without_bridge(pg):
    from time import perf_counter

    from alerts.trading import entry_preparation
    from test_trading_all_hours import form, query
    from test_trading_entry_modes import pending_spec

    engine, factory = pg
    aid, _ = seed(engine, factory)
    with factory.begin() as db:
        acct = service.account(db, aid)
        acct.snapshot = {**acct.snapshot, "quotes": {}, "ea_online": False,
                         "split_pending_expiry_v1": True, "pending_expiry_receipt_v1": True}
        draft = query(acct, form(), key="hours-unresolved")

    def save(q):
        with factory.begin() as db:
            acct = service.account_unlocked(db, aid, write=True, allow_unknown=True)
            return service.idempotent(db, acct, q, service.save_draft_plan)

    samples = {"save": [], "review": []}
    with factory.begin() as writer, ThreadPoolExecutor(max_workers=2) as pool:
        service.account(writer, aid)
        results = list(pool.map(save, [draft, draft]))
        assert results[0]["id"] == results[1]["id"]
        for i in range(20):
            q = query(acct, pending_spec(), key=f"hours-{i}", entry_terms={"hours": 168, "days": 30})
            start = perf_counter()
            saved = save(q)
            samples["save"].append(perf_counter() - start)
            start = perf_counter()
            with factory.begin() as db:
                current = service.account_unlocked(db, aid)
                result = entry_preparation.review(db, current, service.plan(db, current, saved["id"]))
                assert not result["issues"]
            samples["review"].append(perf_counter() - start)
    for name, durations in samples.items():
        ordered = sorted(durations)
        print(name, "ms P50/P95", round(ordered[9]*1000, 2), round(ordered[18]*1000, 2))


@pytest.mark.parametrize("competing", [False, True])
@pytest.mark.parametrize("recovery", [False, True])
def test_opening_dispatch_is_unique_across_workers_and_restart(pg, monkeypatch, competing, recovery):
    from alerts.storage import Preference
    from alerts.trading import management
    from alerts.trading.workflow_actions import MINIMUM_FORMAT_KEY
    from conftest import trading_heartbeats
    from test_trading_opening_policy import opening_ready

    engine, factory = pg
    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    snap = snapshot()
    with factory.begin() as db:
        db.add(Preference(key=MINIMUM_FORMAT_KEY, value={"minimum": 1}))
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("opening"),
                         enabled=True, snapshot=snap.model_dump(), observed_at=snap.captured_at,
                         generation=1, sequence=1)
        db.add(acct)
        db.flush()
        aid = acct.id
    pid, _, _, _ = opening_ready(factory, aid, monkeypatch, [14, 15], competing=competing, recovery=recovery)
    gate = threading.Barrier(2)

    def run(_):
        gate.wait(timeout=10)
        with factory.begin() as db:
            acct = service.account(db, aid)
            management.tick(db, acct)
            return bridge.dispatch(db, acct, 1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        frames = [f for f in pool.map(run, range(2)) if f]
    assert len(frames) == 1
    assert frames[0]["opening_guard"]["branch"] == "retest"
    engine.dispose()
    with factory.begin() as db:
        acct = service.account(db, aid)
        management.tick(db, acct)
        assert bridge.dispatch(db, acct, 1) is None
        cmd, = db.scalars(select(m.Command)).all()
        assert db.get(Preference, MINIMUM_FORMAT_KEY).value["minimum"] == (6 if recovery else 5)
        assert cmd.plan_id == pid and cmd.id == frames[0]["command_id"]


def test_candle_reprice_fenced_across_workers_and_rollback(pg, monkeypatch):
    from alerts.storage import Preference
    from alerts.trading import workflow_actions
    from conftest import trading_heartbeats
    from test_trading_candle_initial import ready

    engine, factory = pg
    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    snap = snapshot()
    with factory.begin() as db:
        db.merge(Preference(key=workflow_actions.MINIMUM_FORMAT_KEY, value={"minimum": 1}))
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("test-candle"),
                         enabled=True, snapshot=snap.model_dump(), observed_at=snap.captured_at,
                         generation=1, sequence=1)
        db.add(acct)
        db.flush()
        aid = acct.id
        facts = ready(db, acct, monkeypatch)
        facts.update(sl="1.10560", high="1.10500")
        original = db.scalar(select(m.Command)).id
    with factory.begin() as db, monkeypatch.context() as old:
        old.setattr(workflow_actions, "WORKFLOW_FORMAT", 7)
        with pytest.raises(RuntimeError, match="Unsupported OMS"):
            workflow_actions.check_execution_format(db)
    with factory() as db:
        workflow_actions.check_execution_format(db)
        assert bridge.dispatch(db, service.account(db, aid), 1)["command_id"] != original
        db.rollback()
    gate = threading.Barrier(2)

    def dispatch(_):
        gate.wait(timeout=10)
        with factory.begin() as db:
            return bridge.dispatch(db, service.account(db, aid), 1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        frames = [f for f in pool.map(dispatch, range(2)) if f]
    assert len(frames) == 1 and frames[0]["payload"]["lots"] == "0.02"
    with factory.begin() as db:
        old = db.get(m.Command, original)
        assert old.state == "expired" and old.payload["lots"] == "0.03"
        assert db.scalar(select(func.count()).select_from(m.Command)) == 2
        assert bridge.dispatch(db, service.account(db, aid), 1) is None


def test_mt4_locks_account_live_rows_before_first_publication(pg, monkeypatch):
    from alerts import mt4_continuation as mt
    from alerts.market_datasets import register_dataset
    from alerts.storage import LiveState
    from sqlalchemy.exc import OperationalError

    engine, factory = pg
    Base.metadata.create_all(engine)
    keys = []
    with factory.begin() as db:
        for name, symbol in (("a", "EURUSD"), ("a", "XAUUSD"), ("b", "EURUSD")):
            binding = dict(environment="demo", broker="Dukascopy", server=name)
            if not db.get(m.Account, name):
                db.add(m.Account(id=name, identity=binding, token_hash=name, snapshot={}))
            identity = mt.identity_for(name, binding, symbol)
            register_dataset(db, identity, logical_symbol=symbol, label=symbol, calendar="utc0",
                             precision=5, volume_kind="unavailable", volume_unit=None)
            db.add(LiveState(dataset_id=identity.key))
            keys.append(identity.key)
            db.flush()

    seen = []

    def publish(db, account_id, binding, snap, generation, sequence, state, identity, stamp):
        seen.append(identity.key)
        for key in keys[:2]:
            with pytest.raises(OperationalError) as exc, factory.begin() as other:
                other.get(LiveState, key, with_for_update={"nowait": True})
            assert exc.value.orig.sqlstate == "55P03"
        with factory.begin() as other:
            assert other.get(LiveState, keys[2], with_for_update={"nowait": True})

    monkeypatch.setattr(mt, "publish", publish)
    with factory.begin() as db:
        mt.publish_all(db, "a")
    assert sorted(seen) == sorted(keys[:2])


def test_validation_slot_and_expiry_do_not_change_trading(pg):
    from alerts.simulation.retention import TRACE_TTL, collect
    from alerts.storage import now_ms
    from sqlalchemy.exc import IntegrityError

    engine, factory = pg
    Base.metadata.create_all(engine)
    def queued(key):
        return m.Validation(owner="reader", account_id="synthetic", request_key=key,
                            intent="demo", mode="quick", status="queued",
                            frozen={"private": True}, report={"cases": [{"evidence": [1]}]})
    with factory.begin() as db:
        first = queued("a")
        db.add(first)
    with pytest.raises(IntegrityError), factory.begin() as db:
        db.add(queued("b"))
    with factory.begin() as db:
        db.get(m.Validation, first.id).status = "completed"
    with factory.begin() as db:
        db.add(queued("c"))
        collect(db, now_ms()+TRACE_TTL+1)
    with factory.begin() as db:
        old = db.get(m.Validation, first.id)
        assert old.report["trace_expired"] and not old.frozen
        assert db.query(m.Validation).filter_by(status="queued").one().frozen
        assert not db.query(m.Command).count()


def test_history_review_freezes_only_observed_events_and_never_dispatches(pg, monkeypatch):
    from alerts.simulation import jobs
    from alerts.simulation.history import Replay
    from alerts.storage import now_ms

    engine, factory = pg
    account, query = seed(engine, factory)
    monkeypatch.setattr(jobs, "transaction", factory.begin)
    monkeypatch.setattr(jobs.POOL, "submit", lambda fn, ident: fn(ident))
    end = now_ms()
    with factory.begin() as db:
        db.add(m.Grant(agent_id=jobs.MOBILE.agent_id, account_id=account))
        for at, payload in ((end-40, ["invalid"]), (end-30, {"order": ["invalid"]}),
                            (end-20, {"code": "INVALID_STOPS", "token": "private"}),
                            (end, {"code": "FUTURE"})):
            db.add(m.Event(account_id=account, plan_id=query.plan_id, observed_at=at,
                           source_key=str(at), kind="example", payload=payload))
    q = Replay(account_id=account, plan_id=query.plan_id, mode="investigate",
               from_ms=end-60000, to_ms=end, idempotency_key="history")
    run = jobs.submit(jobs.MOBILE, q)
    assert jobs.submit(jobs.MOBILE, q)["run_id"] == run["run_id"]
    report = jobs.read(jobs.MOBILE, jobs.Query(account_id=account, run_id=run["run_id"], scenario="H04"))
    assert report["status"] == "completed" and report["verdict"] == "failed"
    assert "private" not in str(report) and "FUTURE" not in str(report)
    assert "模拟开市" not in report["assumptions"]
    with factory.begin() as db:
        assert not db.query(m.Command).count()


def test_practice_requires_public_source_on_every_read(pg, monkeypatch):
    from alerts import storage as st
    from alerts.capabilities.context import CapabilityError
    from alerts.simulation import playback, sessions

    engine, factory = pg
    Base.metadata.create_all(engine)
    monkeypatch.setattr(sessions, "transaction", factory.begin)
    sid = str(uuid.uuid4())
    with factory.begin() as db:
        db.add(st.Instrument(id="test", symbol="EUR/USD", label="test", calendar="ny17", precision=5, enabled=False))
        db.flush()
        db.add(st.MarketDataset(id="feed", instrument_id="test", logical_symbol="EURUSD",
            identity={"source":"dukascopy","account_scope":"public","basis":"bid","provider_symbol":"EUR/USD"},volume_kind="ticks"))
        db.flush()
        db.add(st.HistoryVersion(id="v", dataset_id="feed",start=1,end=100,cursor=100,
                                 status="published",published_at=100))
        db.add(m.Simulation(id=sid,owner="practice:mobile",version=1,status="active",
            updated_at=st.now_ms(),checkpoint={},receipts={},
            view={"at":60,"playback":{"at":10,"source":"v","symbol":"EURUSD"}}))
    req = sessions.SimulationRequest(action="inspect",session_id=sid,account_id="sim-"+sid,
                                     version=1,idempotency_key="read")
    assert sessions.run(None,req,practice=True)["at"]==60
    with factory.begin() as db:
        assert playback.home(db)["sessions"][0]["at"]==60
        row = db.get(m.Simulation, sid)
        row.view = {**row.view, "playback":{**row.view["playback"],"source":"missing"}}
        for name,scope in (("mt4","public"),("dukascopy","sha256:"+"0"*64)):
            db.add(st.Instrument(id=name,symbol="EURUSD",source=name,label=name,calendar="ny17",precision=5))
            db.flush()
            db.add(st.MarketDataset(id=name,instrument_id=name,logical_symbol="EURUSD",
                identity={"source":name,"account_scope":scope,"basis":"bid","provider_symbol":"EURUSD"},volume_kind="ticks"))
            db.flush()
            db.add(st.HistoryVersion(id=name,dataset_id=name,start=1,end=100,cursor=100,
                                     status="published",published_at=100))
    with factory.begin() as db:
        assert not playback.home(db)["sessions"]
        assert [v["id"] for v in playback.home(db)["sources"]]==["v"]
        for source in ("mt4","dukascopy"):
            with pytest.raises(CapabilityError):
                playback.verify(db,{"source":source})
    with pytest.raises(CapabilityError):
        sessions.run(None,req,practice=True)
