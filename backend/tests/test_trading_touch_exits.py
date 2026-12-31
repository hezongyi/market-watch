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


def open_group(database, aid, terminal, mode, fills=3, *, protect=False):
    body = spec()
    body["steps"][0]["intent"]["tp"] = "0"
    if protect:
        guard = pending_spec()["steps"][1]
        guard.pop("after")
        guard["condition"]["threshold"] = "8"
        body["steps"].append(guard)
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
        elif mode in {"cancel", "keep", "instant", "single"}:
            step["intent"]["close_remaining"] = True
            if mode not in {"instant", "single"}:
                step["exit_window_seconds"] = 30
            if mode not in {"keep", "single"}:
                step.update(trigger="entry", targets=["entry"], exit_scope="selected_positions",
                            cancel_entry_remainder=True)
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
        heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 13}}
        account.snapshot = dict(account.snapshot, gateway_workflow=13)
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


@pytest.mark.parametrize("mode", ["cancel", "instant", "keep"])
def test_touch_flatten_cancel_only_if_approved(database, account_id, broker, mode):
    from alerts.trading import touch, workflow_actions

    key = open_group(database, account_id, broker, mode, fills=1)
    with database.begin() as db:
        plan = db.get(m.Plan, key)
        gate = workflow_actions.control(db, plan)
        assert not gate.facts.get("cancel_entry")
        before = gate.sequence
    actions = []
    for _ in range(1 if mode == "keep" else 3):
        with database.begin() as db:
            acct = service.account(db, account_id)
            quote(acct, "1.08000")
            management.tick(db, acct)
        frame, _ = roundtrip(database, account_id, broker)
        actions.append(frame["payload"]["action"])
    for _ in range(2):
        tick(database, account_id)
    with database.begin() as db:
        plan = db.get(m.Plan, key)
        gate = workflow_actions.control(db, plan)
        info = touch.progress(db, service.account(db, account_id), plan)
        assert actions.count("close") == 1
        assert actions.count("cancel") == (0 if mode == "keep" else 2)
        assert gate.sequence == before + (0 if mode == "keep" else 1)
        assert gate.facts.get("cancel_entry") == (None if mode == "keep" else plan.approved_version)
        assert D(info["pending"]) == (D(".07") if mode == "keep" else 0)
        assert len(list(db.scalars(select(m.Command)))) == 3 + len(actions)


@pytest.mark.parametrize("linked", [True, False])
def test_exit_signal_does_not_close_late_fill(database, account_id, broker, linked):
    from alerts.storage import now_ms
    from alerts.trading import touch, workflow_actions
    from alerts.trading.schemas import PlanSpec

    key = open_group(database, account_id, broker, "cancel" if linked else "keep", fills=1)
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, key)
        revision = db.get(m.Revision, (key, plan.approved_version))
        rules = PlanSpec.model_validate(revision.spec)
        quote(acct, "1.08000")
        portions.collect(db, acct, plan, rules, now_ms())
        gate = workflow_actions.control(db, plan)
        assert gate.facts.get("cancel_entry") == (plan.approved_version if linked else None)
        sequence = gate.sequence
    # A second ticket fills after the exit signal but before its cancellation can be sent.
    fill(database, account_id, broker, 1)
    with database.begin() as db:
        gate = db.get(m.PlanControl, key)
        if linked:
            assert gate.facts["cancel_entry"] == 1 and gate.facts["filled_during_cancel"]
        assert gate.sequence == sequence + int(linked)
    for _ in range(2 if linked else 1):
        tick(database, account_id)
        roundtrip(database, account_id, broker)
    for _ in range(2):
        tick(database, account_id)
    with database.begin() as db:
        plan = db.get(m.Plan, key)
        info = touch.progress(db, service.account(db, account_id), plan)
        assert D(info["position"]) == D(".03")
        assert D(info["cancelled" if linked else "pending"]) == D(".04")
        assert len(list(db.scalars(select(m.Command)))) == 4 + int(linked)
        assert workflow_actions.control(db, plan).sequence == sequence + int(linked)
        assert plan.state == "active"


def test_linked_cancel_requires_explicit_touch_flatten():
    from alerts.trading.schemas import PlanSpec

    legacy = pending_spec()
    assert all("cancel_entry_remainder" not in item for item in PlanSpec.model_validate(legacy).model_dump()["steps"])
    step = legacy["steps"][-1]
    step["cancel_entry_remainder"] = True
    with pytest.raises(ValueError, match="联动撤销"):
        PlanSpec.model_validate(legacy)
    touch = spec()
    touch["steps"].append(step)
    with pytest.raises(ValueError, match="联动撤销"):
        PlanSpec.model_validate(touch)
    step["cancel_entry_remainder"] = "true"
    with pytest.raises(ValueError):
        PlanSpec.model_validate(touch)


@pytest.mark.parametrize("linked", [True, False])
def test_rejected_touch_close_keeps_protection(database, account_id, broker, linked):
    from alerts.trading import bridge, schemas, touch

    key = open_group(database, account_id, broker, "instant" if linked else "keep",
                     fills=1 if linked else 2, protect=True)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09190")
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        assert frame["payload"]["action"] == "close"
        bridge.receipt(db, acct, 1, schemas.Receipt(command_id=frame["command_id"],
                       state="rejected", evidence={"reason": "MT4 error 130"}))
        snap = broker.snapshot()
        bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(dict(snap, sequence=acct.sequence+1)))
    tick(database, account_id)
    with database.begin() as db:
        plan = db.get(m.Plan, key)
        assert plan.state == "active"
        evidence = db.get(m.ConditionState, (key, plan.approved_version, "reduce0")).evidence
        assert evidence["exit_interrupted"] and evidence["consumed"] and not evidence["exit_triggered"]
        assert evidence["reason"] == "GROUP_EXIT_INCOMPLETE"
        assert evidence["targets"][0]["state"] == "rejected"
    if linked:
        for _ in range(2):
            tick(database, account_id)
            frame, _ = roundtrip(database, account_id, broker)
            assert frame["payload"]["action"] == "cancel"
    with database.begin() as db:
        acct = service.account(db, account_id)
        info = touch.progress(db, acct, db.get(m.Plan, key))
        assert D(info["pending"]) == (0 if linked else D(".04"))
        quote(acct, "1.08400")
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        assert frame["payload"]["action"] == "modify"
        assert D(frame["payload"]["sl"]) == D("1.10200")
        assert sum(c.payload["action"] == "close" for c in db.scalars(select(m.Command))) == 1


@pytest.mark.parametrize("mode", ["keep", "single"])
def test_touch_single_exit_failure_is_local(database, account_id, broker, monkeypatch, mode):
    from alerts.trading import bridge, touch

    key = open_group(database, account_id, broker, mode, fills=1, protect=True)
    original = service.submit_command
    attempts = []

    def rejected(db, acct, request, **kwargs):
        if request.step_id == "reduce0":
            attempts.append(request.step_id)
            raise CapabilityError("MANAGEMENT_CONFLICT", "test exit conflict")
        return original(db, acct, request, **kwargs)

    monkeypatch.setattr(service, "submit_command", rejected)
    for price in ["1.09190", "1.09190", "1.08400"]:
        with database.begin() as db:
            acct = service.account(db, account_id)
            quote(acct, price)
            management.tick(db, acct)
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, key)
        assert plan.state == "active"
        assert attempts == ["reduce0"]
        evidence = db.get(m.ConditionState, (key, plan.approved_version, "reduce0")).evidence
        assert evidence["exit_interrupted"] and evidence["reason"] == "MANAGEMENT_CONFLICT"
        assert D(touch.progress(db, acct, plan)["pending"]) == D(".07")
        assert bridge.dispatch(db, acct, 1)["payload"]["action"] == "modify"
