"""A split entry is one authorized exit basis, even after a receipt or process restart."""

from decimal import Decimal as D

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import management, portions, service
from alerts.trading import models as m
from sqlalchemy import select
from test_trading_entry_modes import account_id as account_id
from test_trading_entry_modes import pending_spec, prepare_deferred, start_deferred
from test_trading_management import roundtrip
from test_trading_postgres import pg as pg
from test_trading_revisions import quote
from test_trading_touch_execution import broker as broker
from test_trading_touch_execution import fill, spec, tick

RULE = dict(lot_min="0.02", lot_step="0.01", lot_max="100")


def test_touch_exact_allocation():
    balances = dict(a=D(".04"), b=D(".03"))
    assert portions.distribute(D(".03"), balances, RULE) == {"b": D(".03")}
    assert portions.distribute(D(".05"), balances, RULE) == {"a": D(".02"), "b": D(".03")}
    with pytest.raises(CapabilityError):
        portions.distribute(D(".01"), balances, RULE)
    with pytest.raises(CapabilityError):
        portions.distribute(D(".035"), balances, RULE)
    with pytest.raises(CapabilityError):
        portions.distribute(D(".04"), dict(a=D(".03"), b=D(".03")), RULE)


def open_group(database, aid, terminal, mode, fills=3):
    body = spec()
    body["steps"][0]["intent"]["tp"] = "0"
    for index in range(3 if mode == "portions" else 1):
        step = pending_spec()["steps"][-1]
        step.pop("after")
        step["id"] = f"reduce{index}"
        step["condition"]["threshold"] = str(5 + index)
        if mode != "fraction":
            step["intent"].pop("original_fraction")
        if mode == "portions":
            step.update(
                portions=3, trigger="entry", targets=["entry"], exit_scope="selected_positions"
            )
        elif mode == "fixed":
            step["intent"]["lots"] = "0.05"
        body["steps"].append(step)
    with database.begin() as db:
        acct = service.account(db, aid)
        draft = prepare_deferred(db, acct, body)
        start_deferred(db, acct, draft)
    for _ in range(3):
        tick(database, aid)
        roundtrip(database, aid, terminal)
    for i in range(fills):
        fill(database, aid, terminal, i)
    return draft["id"]


@pytest.fixture(autouse=True)
def synthetic_quotes(monkeypatch):
    from alerts import history_retention
    from alerts.trading import market_basis

    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(
        market_basis,
        "sources",
        lambda *args: {
            "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")
        },
    )
    monkeypatch.setattr(
        market_basis,
        "reference_quote",
        lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym],
    )


@pytest.mark.parametrize("mode", ["fraction", "fixed", "portions"])
def test_touch_exit_restart(database, account_id, broker, mode):
    key = open_group(database, account_id, broker, mode)
    sizes = []
    expected = [".03", ".03", ".04"] if mode == "portions" else [".03", ".02"]
    for index in range(len(expected) + 1):
        with database.begin() as db:
            acct = service.account(db, account_id)
            quote(acct, ["1.09190", "1.08990", "1.08790", "1.08790"][index])
            management.tick(db, acct)
            if index == len(expected):
                break
        # A restarted worker sees the same command before its broker receipt.
        tick(database, account_id)
        frame, _ = roundtrip(database, account_id, broker)
        assert frame["payload"]["action"] == "close"
        sizes.append(D(frame["payload"]["lots"]))
    assert sizes == list(map(D, expected))
    with database.begin() as db:
        assert len(list(db.scalars(select(m.Command)))) == 3 + len(expected)
        if mode == "portions":
            assert (
                len(list(db.scalars(select(m.Event).where(m.Event.kind == "portion_reserved"))))
                == 3
            )
            report = service.plan_view(db, db.get(m.Plan, key))["allocation"]
            assert report["completed"] == 3 and D(report["confirmed"]) == D(".10")


def test_touch_late_fill_cannot_restart_portions(database, account_id, broker):
    key = open_group(database, account_id, broker, "portions", fills=2)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09190")
        management.tick(db, acct)
    frame, _ = roundtrip(database, account_id, broker)
    assert D(frame["payload"]["lots"]) == D(".02")
    fill(
        database,
        account_id,
        broker,
        next(i for i, o in enumerate(broker.snapshot()["orders"]) if o["status"] == "pending"),
    )
    for _ in range(2):
        with database.begin() as db:
            acct = service.account(db, account_id)
            quote(acct, "1.08000")
            management.tick(db, acct)
            plan = db.get(m.Plan, key)
            assert plan.state == "paused_entries"
            report = service.plan_view(db, plan)["allocation"]
            assert report["reserved"] == 1 and not report["verified"]
            assert D(report["confirmed"]) == D(".02")
            assert (
                len(list(db.scalars(select(m.Event).where(m.Event.kind == "portion_reserved"))))
                == 1
            )
            assert len(list(db.scalars(select(m.Command)))) == 4


def test_touch_concurrent_portion(pg, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from alerts.config import settings
    from alerts.storage import Base
    from alerts.trading import bridge
    from conftest import trading_heartbeats
    from test_trading_commands import snapshot

    from adapters.mt4.agent.mock import MockTerminal

    engine, factory = pg
    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    snap = snapshot()
    with factory.begin() as db:
        account = m.Account(
            identity=snap.identity.model_dump(),
            token_hash=bridge.digest_token("fixture"),
            enabled=True,
            snapshot=dict(snap.model_dump(), pending_gtc_v1=True, file_pending_gtc_v1=True),
            observed_at=snap.captured_at,
            generation=1,
            sequence=1,
        )
        db.add(account)
        db.flush()
        aid = account.id
        terminal = MockTerminal(tmp_path / "touch-pg.db", account.snapshot)
        from alerts import runtime_health
        from alerts.storage import Preference

        db.merge(Preference(key="oms.minimum_workflow_format", value={"minimum": 1}))
        heartbeat = db.get(Preference, runtime_health.key("trading_management"))
        heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 12}}
        account.snapshot = dict(account.snapshot, gateway_workflow=12)
    monkeypatch.setattr(settings, "oms_touch_accounts", frozenset({aid}))
    try:
        key = open_group(factory, aid, terminal, "portions")
        barrier = Barrier(2)

        def compete(_):
            with factory.begin() as db:
                barrier.wait(timeout=10)
                acct = service.account(db, aid)
                quote(acct, "1.09190")
                management.tick(db, acct)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(compete, range(2)))
        frame, _ = roundtrip(factory, aid, terminal)
        assert D(frame["payload"]["lots"]) == D(".03")
        with factory.begin() as db:
            assert len(list(db.scalars(select(m.Command).where(m.Command.plan_id == key)))) == 4
            assert (
                len(list(db.scalars(select(m.Event).where(m.Event.kind == "portion_reserved"))))
                == 1
            )
    finally:
        terminal.close()
