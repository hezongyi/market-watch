"""Cover v2 pending-order entries and the controlled direct market open."""

import json

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.config import settings
from alerts.storage import now_ms
from alerts.trading import bridge, management, positions, service, templates
from alerts.trading import models as m
from alerts.trading import schemas as s
from sqlalchemy import select
from test_trading_commands import snapshot
from test_trading_handoff import prepare, transfer_spec
from test_trading_management import roundtrip
from test_trading_revisions import quote, spec, steps

from adapters.mt4.agent.journal import canonical
from adapters.mt4.agent.mock import MockTerminal


@pytest.fixture
def account_id(database):
    snap = snapshot()
    with database.begin() as db:
        account = m.Account(identity=snap.identity.model_dump(),
            token_hash=bridge.digest_token("test-token"), enabled=True,
            snapshot=snap.model_dump(), observed_at=now_ms(), generation=1, sequence=1)
        db.add(account)
        db.flush()
        return account.id


def pending_spec(*, deadline_offset=120_000, expires_offset=300_000):
    sell = steps()[0]["intent"]
    shared = {k: sell[k] for k in ("symbol", "rule_version", "max_spread", "max_deviation", "max_loss_usd")}
    entry = {**sell, "order_type": "sell_limit", "lots": "0.02", "price": "1.10200", "sl": "1.10400", "tp": "1.09800",
             "max_loss_usd": "20"}
    level = dict(kind="at_or_above", source="mt4_r_v1", threshold="1")
    return dict(spec(), schema_version=2, title="待触发挂单计划",
        entry_deadline=now_ms() + deadline_offset, expires_at=now_ms() + expires_offset,
        steps=[
            {"id": "entry", "module": "entry", "intent": entry},
            {"id": "guard", "module": "protection", "after": "entry", "condition": level,
             "intent": {**shared, "action": "modify", "position_step": "entry",
                        "sl_policy": "entry_break_even_v1"}},
            {"id": "half", "module": "exit", "after": "entry",
             "condition": {**level, "threshold": "2"},
             "intent": {**shared, "action": "close", "position_step": "entry",
                        "original_fraction": "0.5"}},
        ])


def activate_pending(database, aid, terminal, body=None):
    with database.begin() as db:
        acct = service.account(db, aid)
        request = prepare(db, acct, body or pending_spec())
        return service.apply_plan(db, acct, request.model_copy(update={
            "confirm_entry": True, "idempotency_key": "pending-entry"}))


def test_pending_entry_waits_then_fills_and_manages(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "pending.db", snapshot().model_dump())
    plan = activate_pending(database, account_id, terminal)
    frame, receipt = roundtrip(database, account_id, terminal)
    assert frame["payload"]["order_type"] == "sell_limit"
    assert frame["payload"]["price"] == "1.10200"
    assert receipt["evidence"]["order"]["status"] == "pending"
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        view = service.plan_view(db, db.get(m.Plan, plan["id"]))
        assert db.get(m.Plan, plan["id"]).state == "active"
        assert view["watch"]["status"] == "pending_entry"
        assert view["watch"]["ticket"] == frame["command_id"]
        assert "等待挂单成交" in view["watch"]["next"]
        assert view["broker_review"]["next_steps"] == []
        assert not db.scalar(select(m.Position))
        # Broker converts the pending order to a position while retaining the marker.
        row = terminal.db.execute("SELECT body FROM facts WHERE key='snapshot'").fetchone()
        snap = json.loads(row[0])
        live = snap["orders"][0]
        live["status"] = "position"
        live["order_type"] = "sell"
        snap["sequence"] = acct.sequence + 1
        snap["captured_at"] = now_ms()
        from alerts.trading import bridge as b
        terminal.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
        terminal.db.commit()
        b.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        pos = db.scalar(select(m.Position))
        assert pos is not None and pos.ticket == live["ticket"]
        quote(acct, "1.10000")
        management.tick(db, acct)
        view = service.plan_view(db, db.get(m.Plan, plan["id"]))
        assert view["watch"]["status"] == "managing"
        assert view["managed_positions"][0]["ticket"] == live["ticket"]
    terminal.close()


def test_pending_entry_expires_and_cancels(database, account_id, tmp_path, monkeypatch):
    terminal = MockTerminal(tmp_path / "expiry.db", snapshot().model_dump())
    body = pending_spec(deadline_offset=3_000)
    plan = activate_pending(database, account_id, terminal, body)
    roundtrip(database, account_id, terminal)
    cutoff = body["entry_deadline"]
    from alerts.trading import management as mgmt

    monkeypatch.setattr(mgmt, "now_ms", lambda: cutoff + 100)
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        cancel = db.scalar(select(m.Command).where(m.Command.plan_id == plan["id"],
            m.Command.step_id == "entry-cancel"))
        assert cancel and cancel.payload["action"] == "cancel"
    with database.begin() as db:
        acct = service.account(db, account_id)
        frame = bridge.dispatch(db, acct, 1)
        assert frame["payload"]["action"] == "cancel"
    receipt = terminal.execute(frame)
    with database.begin() as db:
        acct = service.account(db, account_id)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
        snap = terminal.snapshot()
        snap["sequence"] = acct.sequence + 1
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        management.tick(db, acct)
        assert db.get(m.Plan, plan["id"]).state == "expired"
        assert not acct.snapshot["orders"]
    terminal.close()


def test_direct_market_open_fixed_risk_daily_cap_and_hidden_plan(database, account_id, tmp_path, monkeypatch):
    terminal = MockTerminal(tmp_path / "direct.db", snapshot().model_dump())
    monkeypatch.setattr(settings, "direct_entry_daily_limit", 2)
    monkeypatch.setattr(settings, "direct_entry_risk_usd", "10")
    monkeypatch.setattr(settings, "direct_entry_account_risk_usd", "50")
    query = s.DirectOpen(account_id=account_id, idempotency_key="direct-1",
        symbol="EURUSD", order_type="buy", sl="1.09610", tp="1.10610")
    with database.begin() as db:
        acct = service.account(db, account_id)
        info = service.direct_entry_info(db, acct)
        assert info["remaining"] == 2 and info["risk_usd"] == "10"
        cmd = service.idempotent(db, acct, query, service.direct_open)
        assert cmd["payload"]["lots"] == "0.02"
        assert cmd["payload"]["max_loss_usd"] == "10"
        assert service.idempotent(db, acct, query, service.direct_open)["id"] == cmd["id"]
    frame, receipt = roundtrip(database, account_id, terminal)
    assert receipt["state"] == "succeeded" and receipt["evidence"]["order"]["status"] == "position"
    with database.begin() as db:
        acct = service.account(db, account_id)
        pos, = db.scalars(select(m.Position))
        assert pos.source_plan_id == cmd["plan_id"]
        info = service.direct_entry_info(db, acct)
        assert info["used"] == 1 and info["remaining"] == 1
        state = service.state(db, acct)
        assert all(p["id"] != cmd["plan_id"] for p in state["plans"])
        assert state["page"]["plans_total"] == 0
        second = service.idempotent(db, acct, s.DirectOpen(account_id=account_id,
            idempotency_key="direct-2", symbol="EURUSD", order_type="sell", sl="1.10410"),
            service.direct_open)
        assert second["state"] == "accepted"
        with pytest.raises(CapabilityError) as error:
            service.direct_open(db, acct, s.DirectOpen(account_id=account_id,
                idempotency_key="direct-3", symbol="EURUSD", order_type="buy", sl="1.09610"))
        assert error.value.code == "DIRECT_OPEN_LIMIT"
    terminal.close()


def test_direct_open_position_can_transfer_to_plan(database, account_id, tmp_path, monkeypatch):
    terminal = MockTerminal(tmp_path / "direct-transfer.db", snapshot().model_dump())
    monkeypatch.setattr(settings, "direct_entry_daily_limit", 2)
    monkeypatch.setattr(settings, "direct_entry_risk_usd", "10")
    monkeypatch.setattr(settings, "direct_entry_account_risk_usd", "50")
    with database.begin() as db:
        acct = service.account(db, account_id)
        cmd = service.idempotent(db, acct, s.DirectOpen(account_id=account_id,
            idempotency_key="direct-transfer", symbol="EURUSD", order_type="buy", sl="1.09610"),
            service.direct_open)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        item, = positions.list_positions(db, acct, s.PositionQuery(account_id=account_id))["items"]
        assert item["manager_plan_id"] == cmd["plan_id"]
        target = prepare(db, acct, transfer_spec(item))
        result = service.apply_plan(db, acct, target)
        assert result["state"] == "active"
        assert db.get(m.Plan, cmd["plan_id"]).state == "direct"
        _, = result["managed_positions"]
        assert _["manager_plan_id"] == target.plan_id
        state = service.state(db, acct)
        assert all(plan["id"] != cmd["plan_id"] for plan in state["plans"])
    terminal.close()


def test_pending_plan_template_rebinds_order_shape_by_direction(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        source = service.save_plan(db, acct, s.SavePlan(account_id=account_id, expected_version=0,
            idempotency_key="pending-source", spec=pending_spec()))
        saved = templates.save_template(db, acct, s.SaveTemplate(account_id=account_id,
            expected_version=0, idempotency_key="pending-template", name="挂单挂载模板",
            source_plan_id=source["id"], source_version=1, modules=[]), "test")
        assert saved["body"]["steps"][0]["intent"]["order_type"] == "sell_limit"
        body = pending_spec()
        entry = body["steps"][0]["intent"]
        entry.update(order_type="sell_stop", price="1.09900", sl="1.10100", tp="1.09700")
        body["title"] = "套用挂单模板"
        body["template_source"] = {"template_id": saved["template_id"], "version": 1,
            "instances": [["entry", "guard", "half"]]}
        reused = service.save_plan(db, acct, s.SavePlan(account_id=account_id, expected_version=0,
            idempotency_key="pending-reuse", spec=body))
        assert reused["spec"]["steps"][0]["intent"]["order_type"] == "sell_stop"
        assert reused["spec"]["template_source"]["template_id"] == saved["template_id"]


def prepare_deferred(db, acct, body):
    from alerts.trading import entry_preparation

    draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
        idempotency_key="deferred-draft", spec=body))
    approved = entry_preparation.approve(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=draft["id"],
        version=draft["version"], digest=draft["digest"], idempotency_key="deferred-approve"))
    return approved


def start_deferred(db, acct, plan):
    return service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=plan["id"],
        version=plan["version"], control="activate", idempotency_key="deferred-start"))


def test_offline_draft_approval_and_start_wait_for_execution(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "deferred.db", snapshot().model_dump())
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "ea_online": False}
        plan = prepare_deferred(db, acct, pending_spec())
        assert plan["state"] == "approved" and plan["entry_preparation"]["started_at"] is None
        management.tick(db, acct)
        with pytest.raises(CapabilityError) as bypass:
            service.submit_command(db, acct, s.SubmitCommand(account_id=acct.id, plan_id=plan["id"],
                version=1, step_id="entry", idempotency_key="bypass"))
        assert bypass.value.code == "CONDITION_REQUIRED"
        assert not db.scalar(select(m.Command))
        started = start_deferred(db, acct, plan)
        assert started["state"] == "active" and started["entry_preparation"]["started_at"]
        management.tick(db, acct)
        assert not db.scalar(select(m.Command))
        assert service.plan_view(db, db.get(m.Plan, plan["id"]))["supervision"]["reason"] == "EXECUTION_NOT_READY"
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "ea_online": True}
        quote(acct, "1.10300")
        management.tick(db, acct)
        assert not db.scalar(select(m.Command))
        quote(acct, "1.10000")
        management.tick(db, acct)
        command = db.scalar(select(m.Command))
        assert command and command.state == "accepted"
        # Broker moves between registration and dispatch. Preserve the same
        # definitely unsent command and execute only when the fixed price fits.
        quote(acct, "1.10300")
        assert bridge.dispatch(db, acct, 1) is None
        assert command.state == "accepted" and command.generation is None
        quote(acct, "1.10000")
    frame, receipt = roundtrip(database, account_id, terminal)
    assert frame["payload"]["price"] == "1.10200" and receipt["state"] == "succeeded"
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        assert bridge.dispatch(db, acct, 1) is None
        assert len(list(db.scalars(select(m.Command)))) == 1
    terminal.close()


def test_deferred_expiry_without_terminal_and_unknown_never_resends(database, account_id, monkeypatch):
    with database.begin() as db:
        acct = service.account(db, account_id)
        body = pending_spec()
        first = prepare_deferred(db, acct, body)
        start_deferred(db, acct, first)
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        assert frame
        cmd = db.get(m.Command, frame["command_id"])
        cmd.state = "unknown"
        db.flush()
        approved = prepare_deferred(db, acct, body)
        start_deferred(db, acct, approved)
        deadline = body["entry_deadline"]
        monkeypatch.setattr(management, "now_ms", lambda: deadline + 1)
        management.tick(db, acct)
        assert bridge.dispatch(db, acct, 1) is None
        assert db.get(m.Plan, approved["id"]).state == "expired"
        assert list(db.scalars(select(m.Command))) == [cmd]
        assert cmd.state == "unknown"


def test_waiting_deferred_entry_does_not_block_expiry_cancel(database, account_id, tmp_path, monkeypatch):
    terminal = MockTerminal(tmp_path / "queue-priority.db", snapshot().model_dump())
    body = pending_spec(deadline_offset=5000)
    first = activate_pending(database, account_id, terminal, body)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        next_plan = prepare_deferred(db, acct, pending_spec())
        start_deferred(db, acct, next_plan)
        management.tick(db, acct)
        waiting = db.scalar(select(m.Command).where(m.Command.plan_id == next_plan["id"]))
        assert waiting.state == "accepted"
        quote(acct, "1.10300")
        assert bridge.dispatch(db, acct, 1) is None
        monkeypatch.setattr(management, "now_ms", lambda: body["entry_deadline"] + 1)
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        cmd = db.get(m.Command, frame["command_id"])
        assert cmd.plan_id == first["id"] and cmd.payload["action"] == "cancel"
        assert waiting.state == "accepted" and waiting.generation is None
    terminal.close()
