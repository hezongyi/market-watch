from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.config import settings
from alerts.trading import bridge, management, service, touch
from alerts.trading import models as m
from alerts.trading import schemas as s
from sqlalchemy import select
from test_trading_entry_modes import account_id as account_id
from test_trading_entry_modes import pending_spec, prepare_deferred, start_deferred
from test_trading_management import roundtrip
from test_trading_postgres import pg as pg

from adapters.mt4.agent.journal import canonical
from adapters.mt4.agent.mock import MockTerminal


def spec(parts=3):
    body = pending_spec()
    body.pop("entry_deadline")
    body.update(
        entry_policy={"mode": "touch_v1", "parts": parts},
        expires_at=None,
        management_end="until_flat",
    )
    body["steps"] = body["steps"][:1]
    body["steps"][0]["intent"].update(lots="0.10", max_loss_usd="40")
    return body


@pytest.fixture
def broker(database, account_id, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "oms_touch_accounts", frozenset({account_id}))
    with database.begin() as db:
        acct = service.account(db, account_id)
        from alerts import runtime_health
        from alerts.storage import Preference

        heartbeat = db.get(Preference, runtime_health.key("trading_management"))
        heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 12}}
        acct.snapshot = dict(
            acct.snapshot, pending_gtc_v1=True, file_pending_gtc_v1=True, gateway_workflow=12
        )
        terminal = MockTerminal(
            tmp_path / "touch.db",
            {k: v for k, v in acct.snapshot.items() if k != "gateway_workflow"},
        )
    yield terminal
    terminal.close()


def tick(database, account_id):
    with database.begin() as db:
        management.tick(db, service.account(db, account_id))


def fill(database, aid, terminal, index):
    snap = terminal.snapshot()
    order = snap["orders"][index]
    order["status"] = "position"
    order["order_type"] = order["order_type"].split("_")[0]
    del order["gtc"]
    with terminal.db:
        terminal.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
    with database.begin() as db:
        acct = service.account(db, aid)
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(dict(snap, sequence=acct.sequence + 1)))


def test_touch_three(database, account_id, broker):
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_deferred(db, acct, spec())
        start_deferred(db, acct, draft)
    for qty in ("0.03", "0.03", "0.04"):
        tick(database, account_id)
        frame, _ = roundtrip(database, account_id, broker)
        assert frame["payload"]["lots"] == qty
        assert frame["payload"]["gtc"] and "pending_until" not in frame["payload"]
    for i in (1, 2, 0):
        fill(database, account_id, broker, i)
        tick(database, account_id)
        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = db.get(m.Plan, draft["id"])
            data = service.plan_view(db, plan)["entry_progress"]
            assert data["triggered"] and Decimal(data["filled"]) + Decimal(
                data["pending"]
            ) == Decimal("0.10")
            assert not bridge.dispatch(db, acct, 1)
    with database.begin() as db:
        rows = list(db.scalars(select(m.Position)))
        assert len(rows) == 3 and len({r.group_id for r in rows}) == 1
        assert len(list(db.scalars(select(m.Assignment)))) == 3
        assert len(list(db.scalars(select(m.Command)))) == 3


def test_only_touch(database, account_id, broker):
    with database.begin() as db:
        acct = service.account(db, account_id)
        with pytest.raises(CapabilityError, match="触价"):
            service.save_plan(
                db,
                acct,
                s.SavePlan(
                    account_id=acct.id,
                    expected_version=0,
                    idempotency_key="old",
                    spec=pending_spec(),
                ),
            )


def test_market_parts(database, account_id, broker):
    from alerts.storage import now_ms

    q = s.DirectOpen(
        account_id=account_id,
        idempotency_key="direct-test",
        symbol="EURUSD",
        entry_policy=dict(mode="manual_v1", parts=3),
        order_type="buy",
        risk_usd="40",
        sl="1.09700",
        review=dict(observed_at=now_ms(), lots="0.10", price="1.10010", rule_version="v1"),
    )
    with database.begin() as db:
        acct = service.account(db, account_id)
        result = service.idempotent(db, acct, q, service.direct_open)
        assert result["entry_progress"]["parts"] == 3
    for qty in ("0.03", "0.03", "0.04"):
        frame, _ = roundtrip(database, account_id, broker)
        assert frame["payload"]["lots"] == qty
    with database.begin() as db:
        acct = service.account(db, account_id)
        info = service.direct_open_state(db, acct, q.idempotency_key)
        assert info["command"]["entry_progress"]["filled"] == "0.10"
        assert info["direct_entry"]["used"] == 1
        service.idempotent(db, acct, q, service.direct_open)
        assert not bridge.dispatch(db, acct, 1)


@pytest.mark.parametrize("offline", [False, True])
def test_gtc_roll_then_fill(database, account_id, broker, monkeypatch, offline):
    from alerts.trading import entry_signal, managed_exit, trend_pending
    from test_trading_trend_pending import rolling_spec

    monkeypatch.setattr(settings, "oms_trend_pending_accounts", frozenset({account_id}))
    monkeypatch.setattr(entry_signal, "bind", lambda *a, **kw: None)
    monkeypatch.setattr(managed_exit, "verify_plan_trends", lambda *a, **kw: None)
    monkeypatch.setattr(entry_signal, "verify_source", lambda *a: {"bid": "1.10000"})
    line = {"price": "1.10200"}
    monkeypatch.setattr(trend_pending, "projection", lambda *a: line.copy())
    body = spec()
    body["steps"][0]["condition"] = rolling_spec("sell_limit")["steps"][0]["condition"]
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_deferred(db, acct, body)
        start_deferred(db, acct, draft)
    for i in range(3):
        tick(database, account_id)
        roundtrip(database, account_id, broker)
        with database.begin() as db:
            amount = touch.reserved(db, service.account(db, account_id))
            assert (amount > 0) == (i < 2)
    tickets = {o["ticket"] for o in broker.snapshot()["orders"]}
    line["price"] = "1.10210"
    for i in range(3):
        tick(database, account_id)
        frame, _ = roundtrip(database, account_id, broker)
        assert frame["payload"]["action"] == "modify"
        tickets.remove(frame["payload"]["ticket"])
    line["price"] = "1.10220"
    if offline:
        snap = broker.snapshot()
        order = snap["orders"][1]
        order.update(status="position", order_type="sell")
        order.pop("gtc")
        with database.begin() as db:
            acct = service.account(db, account_id)
            acct.observed_at -= 9 * 3600_000
            acct.token_hash = bridge.digest_token("fixture")
            assert bridge.connect(db, acct, "fixture") == 2
            assert not bridge.dispatch(db, acct, 2)
            bridge.sync(db, acct, 2, s.Snapshot.model_validate(dict(snap, sequence=1)))
    else:
        fill(database, account_id, broker, 1)
    for i in range(3):
        tick(database, account_id)
    with database.begin() as db:
        assert len(list(db.scalars(select(m.Command)))) == 6
        acct = service.account(db, account_id)
        info = touch.progress(db, acct, db.get(m.Plan, draft["id"]))
        assert info["triggered"] and Decimal(info["orders"][1]["price"]) == Decimal("1.10210")
        assert Decimal(info["pending"]) == Decimal(".07")
        assert len(list(db.scalars(select(m.Assignment)))) == 1


def test_partial_cancel_keeps_management(database, account_id, broker):
    from alerts.trading import workflow_actions

    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_deferred(db, acct, spec())
        start_deferred(db, acct, draft)
    for _ in range(2):
        tick(database, account_id)
        roundtrip(database, account_id, broker)
    fill(database, account_id, broker, 0)
    tick(database, account_id)
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, draft["id"])
        info = touch.progress(db, acct, plan)
        assert [info[k] for k in ("position", "pending", "unsent")] == ["0.03", "0.03", "0.04"]
        assert not touch.reserved(db, acct)
        workflow_actions.change(
            db,
            acct,
            s.WorkflowControl(
                idempotency_key="cancel-left",
                account_id=account_id,
                plan_id=plan.id,
                version=1,
                approved_version=1,
                control_seq=workflow_actions.control(db, plan).sequence,
                control="cancel_entry",
            ),
        )
    tick(database, account_id)
    frame, _ = roundtrip(database, account_id, broker)
    assert frame["payload"]["action"] == "cancel"
    tick(database, account_id)
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, draft["id"])
        assert plan.state == "active"
        assert touch.progress(db, acct, plan)["cancelled"] == "0.03"
        assert len(list(db.scalars(select(m.Assignment)))) == 1
        assert not bridge.dispatch(db, acct, 1)


def test_direct_rejection_stops_batch(database, account_id, broker):
    from alerts.storage import now_ms

    q = s.DirectOpen(
        account_id=account_id,
        idempotency_key="direct-stop",
        symbol="EURUSD",
        entry_policy=dict(mode="manual_v1", parts=3),
        order_type="buy",
        risk_usd="40",
        sl="1.09700",
        review=dict(observed_at=now_ms(), lots="0.10", price="1.10010", rule_version="v1"),
    )
    with database.begin() as db:
        service.idempotent(db, service.account(db, account_id), q, service.direct_open)
    roundtrip(database, account_id, broker)
    with database.begin() as db:
        acct = service.account(db, account_id)
        frame = bridge.dispatch(db, acct, 1)
        bridge.receipt(
            db,
            acct,
            1,
            s.Receipt(
                command_id=frame["command_id"],
                state="rejected",
                evidence={"reason": "MT4 error 130"},
            ),
        )
        service.idempotent(db, acct, q, service.direct_open)
        assert not bridge.dispatch(db, acct, 1)
        info = service.direct_open_state(db, acct, q.idempotency_key)["command"]["entry_progress"]
        assert [info[k] for k in ("filled", "rejected", "unsent")] == ["0.03", "0.03", "0.04"]


def test_incompatible_gateway_or_ea(database, account_id, broker):
    with database.begin() as db:
        acct = service.account(db, account_id)
        for missing in (
            dict(gateway_workflow=11),
            dict(file_pending_gtc_v1=False),
            dict(pending_gtc_v1=False),
        ):
            original = acct.snapshot
            acct.snapshot = dict(original, **missing)
            with pytest.raises(CapabilityError):
                touch.require_gtc(acct)
            acct.snapshot = original
        assert not bridge.dispatch(db, acct, 1)


def test_infeasible_ticket_exit():
    from alerts.trading.exits import check_exit_sizes

    body = spec(2)
    step = pending_spec()["steps"][-1]
    step.pop("after")
    step["intent"].pop("original_fraction")
    step.update(portions=3, trigger="entry", targets=["entry"], exit_scope="selected_positions")
    body["steps"].append(step)
    body["steps"][0]["intent"].update(lots="0.06", tp="0")
    with pytest.raises(CapabilityError):
        check_exit_sizes(
            s.PlanSpec.model_validate(body),
            "entry",
            Decimal(".06"),
            dict(lot_min=".02", lot_step=".01", lot_max="10"),
        )


def test_competing_entries_reserve_whole_batch(pg, monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from alerts import runtime_health
    from alerts.storage import Base, Preference
    from alerts.trading import touch_execution
    from conftest import trading_heartbeats
    from test_trading_commands import snapshot

    engine, factory = pg
    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    snap = snapshot()
    raw = dict(snap.model_dump(), pending_gtc_v1=True, file_pending_gtc_v1=True)
    with factory.begin() as db:
        db.merge(Preference(key="oms.minimum_workflow_format", value={"minimum": 1}))
        heartbeat = db.get(Preference, runtime_health.key("trading_management"))
        heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 12}}
        acct = m.Account(
            identity=snap.identity.model_dump(),
            token_hash=bridge.digest_token("fixture"),
            enabled=True,
            snapshot=dict(raw, gateway_workflow=12),
            observed_at=snap.captured_at,
            generation=1,
            sequence=1,
        )
        db.add(acct)
        db.flush()
        aid = acct.id
        monkeypatch.setattr(settings, "oms_touch_accounts", frozenset({aid}))
        plans = []
        for index in range(2):
            body = dict(spec(), title=f"compete-{index}", max_account_risk_usd="32")
            draft = prepare_deferred(db, acct, body)
            start_deferred(db, acct, draft)
            plans.append(draft["id"])
    barrier = Barrier(2, timeout=15)

    def compete(pid):
        barrier.wait()
        with factory.begin() as db:
            acct = service.account(db, aid)
            plan = db.get(m.Plan, pid)
            approved = s.PlanSpec.model_validate(db.get(m.Revision, (pid, 1)).spec)
            return touch_execution.manage(db, acct, plan, approved, acct.observed_at)

    terminal = MockTerminal(tmp_path / "race.db", raw)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(compete, plans)) == ["sent", "wait"]
        for i in range(3):
            roundtrip(factory, aid, terminal)
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(compete, plans))
                assert results.count("sent") == int(i < 2)
        with factory.begin() as db:
            commands = list(db.scalars(select(m.Command)))
            assert len(commands) == 3 and len({cmd.plan_id for cmd in commands}) == 1
    finally:
        terminal.close()
