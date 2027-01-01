"""Cover v2 pending-order entries and the controlled direct market open."""

import json

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.config import settings
from alerts.storage import now_ms
from alerts.trading import bridge, entry_preparation, management, positions, service, templates
from alerts.trading import models as m
from alerts.trading import schemas as s
from sqlalchemy import select
from test_trading_commands import intent, snapshot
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


def split_spec(*, pending=False):
    opening = intent(order_type="buy_limit" if pending else "buy", lots="0.02",
                     price="1.09900" if pending else "1.10010", sl="1.09800", tp="1.10500")
    remainder = {**opening, "lots": "0.03"}
    del remainder["tp"]
    return dict(spec(), schema_version=2, split_entry="broker_tp_v1", entry_deadline=now_ms()+120_000,
                steps=[dict(id="tp-entry", module="entry", intent=opening),
                       dict(id="remainder", module="entry", intent=remainder)])


@pytest.mark.parametrize("pending", [True, False])
def test_split_admission_closed(database, account_id, pending):
    with database.begin() as db:
        acct = service.account(db, account_id)
        body = split_spec(pending=pending)
        with pytest.raises(CapabilityError) as exc:
            service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
                idempotency_key="new-split", spec=body))
        assert exc.value.code == "SINGLE_ENTRY_REQUIRED"
        draft = prepare_split(db, acct, body)
        with pytest.raises(CapabilityError) as exc:
            entry_preparation.approve(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=draft["id"],
                version=1, digest=draft["digest"], idempotency_key="old-split"))
        assert exc.value.code == "SINGLE_ENTRY_REQUIRED"
        assert not db.scalar(select(m.Command))


def prepare_split(db, acct, body):
    # Emulate a persisted draft from before single-entry admission.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(entry_preparation, "require_single_entry", lambda spec: None)
        return legacy_save(db, acct, body)


def legacy_save(db, acct, body):
    return service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
        idempotency_key="split-draft", spec=body))


def start_split(db, acct, draft):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(entry_preparation, "require_single_entry", lambda spec: None)
        approved = entry_preparation.approve(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=draft["id"],
        version=draft["version"], digest=draft["digest"], idempotency_key="split-approve"))
    assert approved["entry_preparation"]["mode"] == "split"
    management.tick(db, acct)
    assert not bridge.dispatch(db, acct, 1)
    service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=draft["id"], version=1,
        control="activate", idempotency_key="split-start"))
    management.tick(db, acct)


@pytest.mark.parametrize("limit,available,issue", [("400", "45", "MARGIN_LIMIT"), ("10", "10000", "ACCOUNT_RISK_LIMIT")])
def test_split_review_checks_combined_exposure(database, account_id, limit, available, issue):
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "free_margin": available}
        draft = prepare_split(db, acct, {**split_spec(), "max_account_risk_usd": limit})
        row = service.plan(db, acct, draft["id"])
        review = service.preview(db, acct, row)
        assert review["issues"] == [issue]
        assert [s["lots"] for s in review["steps"][:2]] == ["0.02", "0.03"]
        with pytest.raises(CapabilityError) as exc:
            start_split(db, acct, draft)
        assert exc.value.code == issue
        assert not db.scalar(select(m.Command))


@pytest.mark.parametrize("reject_second", [False, True])
def test_split_waits_for_fresh_first_ticket_then_manages_known_exposure(database, account_id, tmp_path, reject_second):
    terminal = MockTerminal(tmp_path / "split.db", snapshot().model_dump())
    body = split_spec()
    body["steps"].append(dict(id="first-exit", module="exit", after="tp-entry",
        condition={"kind":"at_or_below", "source":"mt4_exit_v1", "threshold":"1.09500"},
        intent=dict(action="close", position_step="tp-entry", close_remaining=True, symbol="EURUSD",
                    rule_version="v1", max_spread="0.00030", max_deviation="0.00020", max_loss_usd="200")))
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_split(db, acct, body)
        start_split(db, acct, draft)
        first = bridge.dispatch(db, acct, 1)
        assert first["payload"]["lots"] == "0.02" and first["payload"]["tp"] == "1.10500"
        first_receipt = terminal.execute(first)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(first_receipt))
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
    terminal.close()
    terminal = MockTerminal(tmp_path / "split.db", snapshot().model_dump())
    with database.begin() as db:
        acct = service.account(db, account_id)
        capture = terminal.snapshot()
        capture["sequence"] = acct.sequence + 1
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(capture))
        management.tick(db, acct)
        second = bridge.dispatch(db, acct, 1)
        assert second["payload"]["lots"] == "0.03" and "tp" not in second["payload"]
        receipt = terminal.execute(second) if not reject_second else {
            "state": "rejected", "command_id": second["command_id"], "evidence": {"code":"BROKER_REJECTED"}}
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
        capture = terminal.snapshot()
        capture["sequence"] = acct.sequence + 1
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(capture))
        management.tick(db, acct)
        row = service.plan(db, acct, draft["id"])
        view = service.plan_view(db, row)
        assert view["state"] == "active"
        assert [leg["state"] for leg in view["split_entries"]] == ["filled", "rejected" if reject_second else "filled"]
        assert len(view["managed_positions"]) == (1 if reject_second else 2)
        assert len({leg["ticket"] for leg in view["split_entries"]}) == 2
        assert not bridge.dispatch(db, acct, 1)
        quote(acct, "1.09490")
        management.tick(db, acct)
        closing = bridge.dispatch(db, acct, 1)
        assert closing["payload"]["ticket"] == first_receipt["evidence"]["order"]["ticket"]
        assert closing["payload"]["lots"] == "0.02"
    terminal.close()


def test_split_pending_cancels_each_ticket_after_cutoff(database, account_id, tmp_path, monkeypatch):
    capture = {**snapshot().model_dump(), "split_pending_expiry_v1": True, "pending_expiry_v1": True,
               "pending_expiry_receipt_v1": True}
    terminal = MockTerminal(tmp_path / "pending-split.db", capture)
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = capture
        body = {**split_spec(pending=True), "entry_deadline": now_ms()+3_000}
        draft = prepare_split(db, acct, body)
        start_split(db, acct, draft)
    first, first_receipt = roundtrip(database, account_id, terminal)
    with database.begin() as db:
        management.tick(db, service.account(db, account_id))
    second, second_receipt = roundtrip(database, account_id, terminal)
    assert first["payload"]["lots"] == "0.02" and second["payload"]["lots"] == "0.03"
    assert first["payload"]["pending_until"] == second["payload"]["pending_until"] == body["entry_deadline"]
    assert first_receipt["evidence"]["order"]["expiration"] == body["entry_deadline"] // 1000 * 1000
    assert second_receipt["evidence"]["order"]["expiration"] == body["entry_deadline"] // 1000 * 1000
    monkeypatch.setattr(management, "now_ms", lambda: body["entry_deadline"]+1)
    cancelled = []
    for _ in range(2):
        with database.begin() as db:
            management.tick(db, service.account(db, account_id))
        cancel, _ = roundtrip(database, account_id, terminal)
        cancelled.append(cancel["payload"]["ticket"])
    assert set(cancelled) == {first["command_id"], second["command_id"]}
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        row = service.plan(db, acct, draft["id"])
        assert row.state == "expired"
        assert [leg["state"] for leg in service.plan_view(db, row)["split_entries"]] == ["cancelled", "cancelled"]
        assert not acct.snapshot["orders"]
    terminal.close()


@pytest.mark.parametrize("pending", [False, True])
def test_split_group_close_disarms_unfilled_sibling(database, account_id, tmp_path, pending):
    capture = {**snapshot().model_dump(), "split_pending_expiry_v1": True, "pending_expiry_v1": True,
               "pending_expiry_receipt_v1": True}
    terminal = MockTerminal(tmp_path / "split-group.db", capture)
    body = split_spec(pending=pending)
    body["steps"].append(dict(id="all-out", module="exit", trigger="tp-entry",
        targets=["tp-entry", "remainder"], exit_scope="selected_positions",
        condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.10100"),
        intent=dict(action="close", close_remaining=True, position_step="tp-entry", symbol="EURUSD", rule_version="v1",
                    max_spread="0.00030", max_deviation="0.00020", max_loss_usd="200")))
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = capture
        draft = prepare_split(db, acct, body)
        start_split(db, acct, draft)
    first, _ = roundtrip(database, account_id, terminal)
    if pending:
        with database.begin() as db:
            management.tick(db, service.account(db, account_id))
        second, _ = roundtrip(database, account_id, terminal)
        with database.begin() as db:
            acct = service.account(db, account_id)
            fresh = terminal.snapshot()
            fresh["orders"][0].update(status="position", order_type="buy")
            fresh["sequence"] = acct.sequence + 1
            terminal.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(fresh),))
            terminal.db.commit()
            bridge.sync(db, acct, 1, s.Snapshot.model_validate(fresh))
            management.tick(db, acct)
        cancelled, _ = roundtrip(database, account_id, terminal)
        assert cancelled["payload"]["action"] == "cancel" and cancelled["payload"]["ticket"] == second["command_id"]
    with database.begin() as db:
        management.tick(db, service.account(db, account_id))
    closed, _ = roundtrip(database, account_id, terminal)
    assert closed["payload"]["action"] == "close" and closed["payload"]["ticket"] == first["command_id"]
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        view = service.plan_view(db, service.plan(db, acct, draft["id"]))
        assert view["state"] == "completed"
        assert [leg["state"] for leg in view["split_entries"]] == ["closed", "cancelled" if pending else "skipped"]
        assert not bridge.dispatch(db, acct, 1)
    terminal.close()


@pytest.mark.parametrize("fixed", [False, True])
def test_pending_entry_waits_then_fills_and_manages(database, account_id, tmp_path, monkeypatch, fixed):
    from alerts.storage import Preference
    from alerts.trading import supervision, workflow, workflow_issues

    monkeypatch.setattr(supervision, "unavailable", lambda *_: None)
    terminal = MockTerminal(tmp_path / "pending.db", snapshot().model_dump())
    body = pending_spec()
    if fixed:
        body["steps"] = body["steps"][:1]
    plan = activate_pending(database, account_id, terminal, body)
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
        db.flush()
        at = now_ms()
        key = "oms.watch_gaps." + acct.id
        legacy = dict(id="legacy", version=1, reason="PENDING_ENTRY", since=at - 200000)
        db.add(Preference(key=key, value={plan["id"]: legacy}))
        db.flush()

        def scan():
            workflow_issues.scan(db, acct, at)
            db.flush()
            return workflow.read(db, acct, plan["id"], sample=at)[0]["workflow"]

        for _ in range(2):
            w = scan()
            assert (w["group"], w["phase"], w["watch_gap"]) == ("watching", "pending", None)
            assert not db.get(Preference, key).value
        assert db.query(m.Event).filter_by(kind="workflow_recovered", plan_id=plan["id"]).count() == 1
        monkeypatch.setattr(supervision, "unavailable", lambda *_: "trading_management")
        assert scan()["phase"] == "unstable"
        monkeypatch.setattr(supervision, "unavailable", lambda *_: None)
        assert scan()["phase"] == "recovering"
        at += 6000
        with monkeypatch.context() as clock:
            clock.setattr(supervision, "now_ms", lambda: at)
            management.tick(db, acct)
            db.flush()
            assert scan()["phase"] == "pending"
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
        if fixed:
            at = now_ms()
            w = scan()
            assert (w["group"], w["phase"], w["managing"]) == ("watching", "fixed_stop", False)
            acct.snapshot["orders"][0]["sl"] = "1.10500"
            assert scan()["group"] == "processing"
            acct.snapshot["orders"][0]["sl"] = "0"
            assert scan()["phase"] == "reconcile"
        else:
            assert view["watch"]["status"] == "managing"
        assert view["managed_positions"][0]["ticket"] == live["ticket"]
    terminal.close()


def test_pending_entry_expires_and_cancels(database, account_id, tmp_path, monkeypatch):
    terminal = MockTerminal(tmp_path / "expiry.db", snapshot().model_dump())
    body = pending_spec(deadline_offset=3_000)
    plan = activate_pending(database, account_id, terminal, body)
    frame, receipt = roundtrip(database, account_id, terminal)
    assert frame["payload"]["pending_until"] == body["entry_deadline"]
    assert receipt["evidence"]["order"]["expiration"] == body["entry_deadline"] // 1000 * 1000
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


def test_pending_expiration_mismatch_stays_unknown(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "expiry-mismatch.db", snapshot().model_dump())
    body = pending_spec(deadline_offset=60_000)
    plan = activate_pending(database, account_id, terminal, body)
    with database.begin() as db:
        frame = bridge.dispatch(db, service.account(db, account_id), 1)
    receipt = terminal.execute(frame)
    receipt["evidence"]["order"]["expiration"] += 5000
    with database.begin() as db:
        acct = service.account(db, account_id)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
        command = db.scalar(select(m.Command).where(m.Command.plan_id == plan["id"], m.Command.step_id == "entry"))
        assert command.state == "unknown"
        assert command.result["protection_violations"] == ["pending_expiration_mismatch"]
        assert acct.snapshot["orders"] == []
    terminal.close()


def test_broker_minute_expiry_is_accepted_only_early(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "expiry-minute.db", snapshot().model_dump())
    body = pending_spec(deadline_offset=60_000)
    plan = activate_pending(database, account_id, terminal, body)
    with database.begin() as db:
        frame = bridge.dispatch(db, service.account(db, account_id), 1)
    receipt = terminal.execute(frame)
    receipt["evidence"]["order"]["expiration"] = body["entry_deadline"] // 1000 * 1000 - 52_000
    with database.begin() as db:
        acct = service.account(db, account_id)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
        command = db.scalar(select(m.Command).where(m.Command.plan_id == plan["id"], m.Command.step_id == "entry"))
        assert command.state == "succeeded"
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


@pytest.mark.parametrize("add_side", ["sell", "buy"])
def test_pending_entry_accepts_only_same_side_scale_in(database, account_id, add_side):
    body = pending_spec()
    scale = {
        **steps()[2],
        "intent": {**steps()[2]["intent"], "order_type": add_side, "lots": "0.01",
                   "price": "1.09900", "sl": "1.10100" if add_side == "sell" else "1.09700", "tp": "0"},
    }
    body["steps"].insert(2, scale)
    body.update(max_adds=1, group_budget_usd="60", add_deadline=body["expires_at"])
    with database.begin() as db:
        acct = service.account(db, account_id)
        if add_side == "buy":
            with pytest.raises(CapabilityError) as error:
                prepare_deferred(db, acct, body)
            assert error.value.code == "ADD_CONFIGURATION"
        else:
            plan = prepare_deferred(db, acct, body)
            assert plan["state"] == "approved"
            assert {step["module"] for step in plan["spec"]["steps"]} == {"entry", "protection", "add", "exit"}
            assert start_deferred(db, acct, plan)["state"] == "active"
        assert not db.scalar(select(m.Command))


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
        quote(acct, "1.10205")  # Bid remains below the target but inside stop distance.
        management.tick(db, acct)
        assert not db.scalar(select(m.Command))
        quote(acct, "1.10000")
        management.tick(db, acct)
        command = db.scalar(select(m.Command))
        assert command and command.state == "accepted"
        # Broker moves between registration and dispatch. Preserve the same
        # definitely unsent command and execute only when the fixed price fits.
        quote(acct, "1.10205")  # Bid remains below the target but inside stop distance.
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
        approved = prepare_deferred(db, acct, body)
        cmd.state = "unknown"
        db.flush()
        from alerts.capabilities.context import CapabilityError
        with pytest.raises(CapabilityError) as blocked:
            start_deferred(db, acct, approved)
        assert blocked.value.code == "RESULT_UNKNOWN"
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
        quote(acct, "1.10205")  # Bid remains below the target but inside stop distance.
        assert bridge.dispatch(db, acct, 1) is None
        monkeypatch.setattr(management, "now_ms", lambda: body["entry_deadline"] + 1)
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        cmd = db.get(m.Command, frame["command_id"])
        assert cmd.plan_id == first["id"] and cmd.payload["action"] == "cancel"
        assert waiting.state == "accepted" and waiting.generation is None
    terminal.close()


def test_pending_budget_submission(database, account_id):
    body = pending_spec()
    body["steps"][0]["intent"].update(sizing="risk_budget_usd_v1", lots="0.10", max_loss_usd="10",
                                      price="1.10200", sl="1.10620")
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "split_pending_expiry_v1": True, "pending_expiry_receipt_v1": True}
        draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="budget-draft", spec=body))
        review = entry_preparation.review(db, acct, service.plan(db, acct, draft["id"]))
        assert not review["issues"], review
        assert review["steps"][0]["lots"] == "0.02"
        entry_preparation.approve(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=draft["id"],
            version=1, digest=draft["digest"], idempotency_key="budget-approve"))
        assert not db.scalar(select(m.Command))
        service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=draft["id"], version=1,
            control="activate", idempotency_key="budget-start"))
        management.tick(db, acct)
        cmd = db.scalar(select(m.Command))
        assert cmd and cmd.payload["lots"] == "0.02"
        assert bridge.dispatch(db, acct, 1)


@pytest.mark.parametrize("basis", ["price", "sma20_v1","dynamic"])
def test_close_signal_once(database, account_id, monkeypatch, tmp_path, basis):
    from alerts.trading import entry_signal, inputs

    body = pending_spec()
    first = body["steps"][0]
    first["intent"].update(order_type="sell", price="1.10000", sizing="risk_budget_usd_v1",
                           lots="0.10", max_loss_usd="10")
    first["condition"] = dict(kind="price_signal", source="price_signal_v1",
        signal=dict(direction="below", base="1.10000", timeframe="H4", composite_id="test",
                    revision_id="test", calendar="ny17"))
    if basis=="dynamic":
        from alerts import runtime_health
        from alerts.storage import Preference
        from alerts.trading import candle_stop
        from test_trading_candle_initial import POLICY
        first["initial_stop_v1"]=dict(POLICY,shift=1)
        first["intent"].pop("sl")
        first["intent"]["entry_policy"]="candle_initial_v1"
        source=s.MarketBinding(composite_id="test",revision_id="test",calendar="ny17",history_version_id="hist",mapping_id="m")
        monkeypatch.setattr(candle_stop,"binding",lambda *a,**kw:source)
        monkeypatch.setattr(candle_stop,"resolve",lambda *args,**kw:dict(sl="1.10400",start=1,end=kw.get("signal_at")))
        with database.begin() as db:
            role=db.get(Preference,runtime_health.key("trading_management"))
            role.value={**role.value,"watermark":{"workflow":8}}
    if basis == "sma20_v1":
        monkeypatch.setattr(entry_signal, "indicator_admission", lambda *a, **kw: True)
        from alerts.trading import managed_exit

        signal = first["condition"]["signal"]
        signal.pop("base")
        signal.update(basis=basis)

        def chart(db, source, symbol, end, count):
            return [dict(start=i, end=i+1, open="1.10010", high="1.10010", low="1.09990",
                         close="1.09990" if i == end-1 else "1.10010", source_confirmed=True, complete=True)
                    for i in range(end-count, end)]
        monkeypatch.setattr(managed_exit, "candles", chart)
    monkeypatch.setattr(entry_signal, "bind", lambda *args: None)
    monkeypatch.setattr(entry_signal, "verify_source", lambda *args: {})
    times = []
    # Match the synthetic one-millisecond bars used by this replay.
    monkeypatch.setattr("alerts.trading.candle_capture.capture_period", lambda at, *_: (at, at+1))
    monkeypatch.setattr(entry_signal, "periods", lambda *args: iter(times))
    monkeypatch.setattr(inputs, "candle_capture_bar", lambda db, source, left, at: {
        "bar": dict(start=left, end=left+1, close="1.09990", source_confirmed=True, complete=True),
        "atr": "0.002", "history_revision": 1})
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="close-draft", spec=body))
        plan = service.plan(db, acct, draft["id"])
        from types import SimpleNamespace

        from alerts.trading.api import compatible_entry
        request = s.ApprovePlan(account_id=acct.id, plan_id=draft["id"], version=1,
                                digest=draft["digest"], idempotency_key="legacy-approve")
        with pytest.raises(CapabilityError) as denied:
            compatible_entry(SimpleNamespace(entry_v2=False), entry_preparation.approve)(db, acct, request)
        assert denied.value.code == "CLIENT_UPDATE_REQUIRED"
        if basis == "sma20_v1":
            with monkeypatch.context() as patch:
                patch.setattr(entry_signal, "indicator_admission", lambda *a, **kw: False)
                assert service.preview(db, acct, plan)["issues"] == ["INDICATOR_UNVERIFIED"]
        assert service.preview(db, acct, plan)["issues"] == ["NO_ENTRY_CLOSE"]
        times.append((now_ms()+1000, now_ms()+1001))
        assert not service.preview(db, acct, plan)["issues"]
        entry_preparation.approve(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=draft["id"],
            version=1, digest=draft["digest"], idempotency_key="close-approve"))
        service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=draft["id"], version=1,
            control="activate", idempotency_key="close-start"))
        start = entry_preparation.prepared(db, plan).value["started_at"]
        times.clear()
        management.tick(db, acct)
        assert not db.scalar(select(m.Command))
        times.extend([(start, start+1), (start+1, start+2)])
        monkeypatch.setattr(management, "now_ms", lambda: start + 2000)
        management.tick(db, acct)
        management.tick(db, acct)
        cmd, = db.scalars(select(m.Command))
        assert cmd.payload["order_type"] == "sell"
        assert cmd.payload["price"] == acct.snapshot["quotes"]["EURUSD"]["bid"]
        assert cmd.payload["sl"] == "1.10400"
        assert db.get(m.ConditionState, (plan.id, 1, "entry")).evidence["frozen_trigger"]["start"] == start
        assert service.plan_view(db, plan)["approved_entry_summary"]["basis"] == ("price" if basis=="dynamic" else basis)
        if basis=="dynamic":
            assert db.get(m.ConditionState,(plan.id,1,"entry")).evidence["frozen_stop"]["end"]==start+1
    terminal = MockTerminal(tmp_path / "signal.db", snapshot().model_dump())
    try:
        frame, receipt = roundtrip(database, account_id, terminal)
        assert receipt["state"] == "succeeded"
        assert receipt["evidence"]["order"]["sl"] == frame["payload"]["sl"]
        with database.begin() as db:
            acct = service.account(db, account_id)
            management.tick(db, acct)
            assert bridge.dispatch(db, acct, 1) is None
            assert len(acct.snapshot["orders"]) == 1
    finally:
        terminal.close()


@pytest.mark.parametrize("registered", [False, True])
def test_pending_crossed_must_not_retry_on_retrace(database, account_id, registered):
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_deferred(db, acct, pending_spec())
        start_deferred(db, acct, draft)
        if registered:
            management.tick(db, acct)
        quote(acct, "1.10300")
        management.tick(db, acct)
        assert bridge.dispatch(db, acct, 1) is None
        quote(acct, "1.10000")
        management.tick(db, acct)
        assert bridge.dispatch(db, acct, 1) is None
        cmd = db.scalar(select(m.Command))
        if registered:
            assert cmd.state == "rejected" and cmd.result["code"] == "ENTRY_LEVEL_PASSED"
        else:
            assert not cmd and db.get(m.Plan, draft["id"]).state == "stopped"
            with pytest.raises(CapabilityError) as blocked:
                start_deferred(db, acct, draft)
            assert blocked.value.code == "RECONCILIATION_REQUIRED"


def test_legacy_pending_approval_preserves_wait_on_retrace(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_deferred(db, acct, pending_spec())
        plan = db.get(m.Plan, draft["id"])
        approval = entry_preparation.prepared(db, plan)
        approval.value = {"mode": "pending", "started_at": None}
        start_deferred(db, acct, draft)
        quote(acct, "1.10300")
        management.tick(db, acct)
        assert plan.state == "active" and not db.scalar(select(m.Command))
        quote(acct, "1.10000")
        management.tick(db, acct)
        assert bridge.dispatch(db, acct, 1)


@pytest.mark.parametrize("workflow_enabled", [False, True, "reconnect", "deadline", "replacement", "quantity", "late_fill", "late_after_cancel", "history_gap", "prior_gap"])
def test_pause_cancels_resting_entry_before_deadline(database, account_id, tmp_path, workflow_enabled):
    from alerts.trading import workflow, workflow_actions
    terminal = MockTerminal(tmp_path / "pause-pending.db", snapshot().model_dump())
    try:
        with database.begin() as db:
            acct = service.account(db, account_id)
            draft = prepare_deferred(db, acct, pending_spec())
            start_deferred(db, acct, draft)
            management.tick(db, acct)
        _, receipt = roundtrip(database, account_id, terminal)
        with database.begin() as db:
            acct = service.account(db, account_id)
            waiting_snapshot = terminal.snapshot()
            if workflow_enabled == "history_gap":
                original = acct.snapshot["orders"][0]
                acct.snapshot = dict(acct.snapshot, orders=[], history=[dict(original, lots="0.01", status="cancelled")])
                management.tick(db, acct)
                assert workflow.read(db, acct)[0]["workflow"]["phase"] == "reconcile"
                assert db.get(m.Plan, draft["id"]).state != "expired"
                return
            if workflow_enabled:
                workflow_actions.record(db, db.get(m.Plan, draft["id"]), started_version=1)
            service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=draft["id"], version=1,
                control="pause_entries", idempotency_key="pause-pending"))
            management.tick(db, acct)
            management.tick(db, acct)
        frame, cancelled = roundtrip(database, account_id, terminal)
        assert frame["payload"]["action"] == "cancel"
        assert frame["payload"]["ticket"] == receipt["evidence"]["order"]["ticket"]
        assert cancelled["state"] == "succeeded"
        with database.begin() as db:
            acct = service.account(db, account_id)
            if workflow_enabled == "quantity":
                cmd = db.get(m.Command, frame["command_id"])
                cmd.result = {**cmd.result, "order": dict(cmd.result["order"], lots="0.01")}
                db.flush()
                management.tick(db, acct)
                assert workflow.read(db, acct)[0]["workflow"]["phase"] == "reconcile"
                assert db.get(m.Plan, draft["id"]).state == "paused_entries"
                assert not bridge.dispatch(db, acct, 1)
                return
            management.tick(db, acct)
            management.tick(db, acct)
            assert not acct.snapshot["orders"] and not bridge.dispatch(db, acct, 1)
            assert db.get(m.ConditionState, (draft["id"], 1, "entry")).evidence["reason"] == "entry_cancelled"
            if workflow_enabled:
                w = workflow.read(db, acct)[0]["workflow"]
                assert (w["group"], w["phase"], w["primary_action"]) == ("processing", "reapproval", "adjust")
                with pytest.raises(CapabilityError):
                    service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=draft["id"],
                        version=1, control="activate", control_seq=w["control_seq"], idempotency_key="obsolete"))
                assert not bridge.dispatch(db, acct, 1)
                if workflow_enabled in ("prior_gap", "late_after_cancel"):
                    if workflow_enabled == "prior_gap":
                        cmd = db.get(m.Command, frame["command_id"])
                        cmd.result = {**cmd.result, "order": dict(cmd.result["order"], lots="0.01")}
                        db.flush()
                    workflow_actions.change(db, acct, s.WorkflowControl(account_id=acct.id, plan_id=draft["id"],
                        version=1, approved_version=1, control_seq=w["control_seq"], control="cancel_entry",
                        idempotency_key="late-cancel"))
                    if workflow_enabled == "prior_gap":
                        assert db.get(m.Plan, draft["id"]).state == "paused_entries"
                        return
                    assert db.get(m.Plan, draft["id"]).state == "expired"
                if workflow_enabled in ("late_fill", "late_after_cancel"):
                    waiting_snapshot["orders"][0].update(status="position", order_type="sell")
                    waiting_snapshot.update(sequence=acct.sequence+1, captured_at=now_ms())
                    bridge.sync(db, acct, 1, s.Snapshot.model_validate(waiting_snapshot))
                    quote(acct, "1.09990")
                    management.tick(db, acct)
                    w = workflow.read(db, acct)[0]["workflow"]
                    assert w["positions"] == 1 and w["phase"] == "reconcile"
                    assert bridge.dispatch(db, acct, 1)["payload"]["action"] == "modify"
                    return
                if workflow_enabled == "replacement":
                    new = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, plan_id=draft["id"],
                        expected_version=1, spec=dict(pending_spec(), title="V2"), idempotency_key="new-entry"))
                    entry_preparation.approve(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=draft["id"],
                        version=2, digest=new["digest"], control_seq=w["control_seq"], idempotency_key="approve-v2"))
                    seq = db.get(m.PlanControl, draft["id"]).sequence
                    workflow_actions.change(db, acct, s.WorkflowControl(account_id=acct.id, plan_id=draft["id"],
                        version=2, approved_version=2, control_seq=seq, control="cancel_entry",
                        idempotency_key="abandon-v2"))
                elif workflow_enabled == "deadline":
                    from alerts.trading import pending_entry
                    plan = db.get(m.Plan, draft["id"])
                    spec = s.PlanSpec.model_validate(draft["spec"])
                    pending_entry.manage(db, acct, plan, spec, spec.entry_deadline or spec.expires_at,
                                         preparation={"mode": "pending"})
                else:
                    if workflow_enabled == "reconnect":
                        acct.snapshot = {**acct.snapshot, "reconcile_next_snapshot": True}
                    workflow_actions.change(db, acct, s.WorkflowControl(account_id=acct.id, plan_id=draft["id"],
                        version=1, approved_version=1, control_seq=w["control_seq"], control="cancel_entry",
                        idempotency_key="abandon-cancelled"))
                    if workflow_enabled == "reconnect":
                        assert db.get(m.Plan, draft["id"]).state == "paused_entries"
                        acct.snapshot = {**acct.snapshot, "reconcile_next_snapshot": False}
                        management.tick(db, acct)
                db.flush()
                result = workflow.read(db, acct)[0]["workflow"]
                if workflow_enabled == "deadline":
                    assert result["group"] == "processing"
                else:
                    assert (result["group"], result["outcome_code"]) == ("ended", "user_cancelled")
                assert not bridge.dispatch(db, acct, 1)
    finally:
        terminal.close()


def test_pause_ignores_closed_bars_and_resume_keeps_original_deadline(database, account_id, monkeypatch):
    from alerts.trading import entry_signal

    body = pending_spec()
    first = body["steps"][0]
    first["intent"].update(order_type="sell", price="1.10000")
    first["condition"] = dict(kind="price_signal", source="price_signal_v1",
        signal=dict(direction="below", base="1.10000", timeframe="H4", composite_id="test",
                    revision_id="test", calendar="ny17"))
    monkeypatch.setattr(entry_signal, "bind", lambda *args: None)
    times = []

    def schedule(db, source, left, right):
        if right-left > 86400000:
            yield left, left+1000
        else:
            times.append(left)

    monkeypatch.setattr(entry_signal, "periods", schedule)
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_deferred(db, acct, body)
        start_deferred(db, acct, draft)
        plan = db.get(m.Plan, draft["id"])
        prep = entry_preparation.prepared(db, plan)
        started = prep.value["started_at"]
        management.tick(db, acct)
        assert times == [started]
        state = db.get(m.ConditionState, (plan.id, 1, "entry"))
        state.evidence = {"cursor": started+100, "next_check": 0}
        db.flush()
        service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=plan.id, version=1,
            control="pause_entries", idempotency_key="pause-signal"))
        management.tick(db, acct)
        assert times == [started]
        resumed = started + 10000
        monkeypatch.setattr(entry_preparation, "now_ms", lambda: resumed)
        monkeypatch.setattr(management, "now_ms", lambda: resumed+1)
        start_deferred(db, acct, draft)
        management.tick(db, acct)
        assert times == [started, resumed]
        assert prep.value["started_at"] == started
        assert service.plan_view(db, plan)["entry_summary"]["deadline"] == body["entry_deadline"]
        state.evidence = {"frozen_trigger": {"close": "1.09900", "execution_deadline": resumed+5000}}
        db.flush()
        plan.state = "paused_entries"
        with pytest.raises(CapabilityError) as blocked:
            start_deferred(db, acct, draft)
        assert blocked.value.code == "RECONCILIATION_REQUIRED"


@pytest.mark.parametrize("lots,issues", [("0.03", ["RISK_LIMIT"]), ("0.02", [])])
def test_fixed_lot_review_checks_cap_before_approval(database, account_id, lots, issues):
    body = pending_spec()
    body["steps"][0]["intent"].update(lots=lots, max_loss_usd="10", price="1.10200", sl="1.10620")
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "split_pending_expiry_v1": True, "pending_expiry_receipt_v1": True}
        draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="fixed-draft", spec=body))
        review = entry_preparation.review(db, acct, service.plan(db, acct, draft["id"]))
        assert review["issues"] == issues
        if not issues:
            assert float(review["steps"][0]["worst_risk"]) == 8.4
        assert not db.scalar(select(m.Command))


def test_trend_recipe_requires_new_anchors_and_preserves_signal_shape():
    body = pending_spec()
    first = body["steps"][0]
    first["intent"].update(order_type="sell")
    first["condition"] = dict(kind="price_signal", source="price_signal_v1",
        signal=dict(direction="below", basis="trend", timeframe="H4", composite_id="previous",
                    points=[dict(start=i, field="price", price="1.10000") for i in (1000, 2000)],
                    revision_id="previous", calendar="ny17"))
    spec = s.PlanSpec.model_validate(body)
    recipe = templates.recipe(spec, [])
    assert "previous" not in json.dumps(recipe) and "1.10000" not in json.dumps(recipe)
    assert "points" in recipe["required"]
    templates.verify_instance(recipe, spec.steps)
    spec.steps[0].condition.signal.direction = "above"
    with pytest.raises(CapabilityError):
        templates.verify_instance(recipe, spec.steps)


@pytest.mark.parametrize("early", [False, True])
def test_expiry_recheck_requires_exact_newer_same_pending_ticket(database, account_id, tmp_path, early):
    from copy import deepcopy

    terminal = MockTerminal(tmp_path / "expiry-clock.db", snapshot().model_dump())
    body = pending_spec()
    body["entry_deadline"] = body["entry_deadline"] // 60000 * 60000
    plan = activate_pending(database, account_id, terminal, body)
    with database.begin() as db:
        frame = bridge.dispatch(db, service.account(db, account_id), 1)
    response = terminal.execute(frame)
    original = deepcopy(response["evidence"]["order"])
    original["expiration"] = body["entry_deadline"]
    original["open_time"] = "2026.12.22 10:16:10"
    stamp = body["entry_deadline"] + 1000
    if early:
        stamp = original["expiration"] = body["entry_deadline"] - 60000
    response["evidence"].update(order=dict(original, expiration=stamp),
                                journal_recovered=True)
    with database.begin() as db:
        acct = service.account(db, account_id)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(response))
        cmd = db.scalar(select(m.Command).where(m.Command.plan_id == plan["id"], m.Command.step_id == "entry"))
        assert cmd.state == "unknown"
        cmd.updated_at = now_ms() - 100
        if early:
            acct.identity = dict(acct.identity, environment="demo", broker="Dukascopy Bank SA")
            db.flush()
            event = db.scalar(select(m.Event).where(m.Event.command_id == cmd.id, m.Event.kind == "command_unknown"))
            event.observed_at = now_ms() - 100
            db.flush()
            cmd.updated_at = now_ms() + 1
        for change in ({"expiration": body["entry_deadline"] + 1000}, {"lots": "0.5"}, {"open_time": "other"}):
            acct.snapshot = dict(acct.snapshot, orders=[dict(original, **change)], captured_at=now_ms())
            bridge.verify_pending_expiry(db, acct, cmd)
            assert cmd.state == "unknown"
        acct.snapshot = dict(acct.snapshot, orders=[original], captured_at=now_ms())
        bridge.verify_pending_expiry(db, acct, cmd)
        assert cmd.state == "succeeded", (cmd.result.get("protection_violations"), acct.snapshot.get("reconcile_next_snapshot"))
        assert cmd.result["journal_order"]["expiration"] == stamp
    terminal.close()


def test_cancel_rejection_before_fill_snapshot(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "cancel-race.db", snapshot().model_dump())
    try:
        with database.begin() as db:
            acct = service.account(db, account_id)
            draft = prepare_deferred(db, acct, pending_spec())
            start_deferred(db, acct, draft)
            management.tick(db, acct)
        opening, _ = roundtrip(database, account_id, terminal)
        with database.begin() as db:
            from alerts.trading.workflow_actions import change
            acct = service.account(db, account_id)
            change(db,acct,s.WorkflowControl(account_id=acct.id,plan_id=draft["id"],version=1,
                approved_version=1,control_seq=0,control="cancel_entry",idempotency_key="race"))
            management.tick(db,acct)
            cancel = bridge.dispatch(db,acct,1)
            assert cancel["payload"]["action"]=="cancel"
            cmd=db.get(m.Command,cancel["command_id"])
            rejection = s.Receipt(command_id=cmd.id, state="rejected",
                                  evidence={"reason": "ticket already filled"})
            bridge.receipt(db, acct, 1, rejection)
            bridge.receipt(db, acct, 1, rejection)
            assert cmd.state == "rejected"
            db.flush()
            management.tick(db,acct)
            row=db.get(m.Plan,draft["id"])
            assert row.state=="paused_entries"
            snap=terminal.snapshot()
            snap["orders"][0].update(status="position",order_type="sell")
            snap.update(sequence=acct.sequence+1,captured_at=now_ms())
            bridge.sync(db,acct,1,s.Snapshot.model_validate(snap))
            quote(acct,"1.10000")
            management.tick(db,acct)
            assert db.scalar(select(m.Position)).origin_key==opening["command_id"]
            assert not db.get(m.PlanControl,row.id).facts.get("cancel_entry")
            assert row.state=="paused_entries"
            assert len([c for c in db.scalars(select(m.Command)) if c.payload["action"]=="open"])==1
    finally:
        terminal.close()


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_workflow_unsent_entry_deadline(database, account_id, delta):
    with database.begin() as db:
        acct = service.account(db, account_id)
        body = pending_spec()
        draft = prepare_deferred(db, acct, body)
        row = db.get(m.Plan, draft["id"])
        expired = entry_preparation.expire_unsent(
            db, acct, row, s.PlanSpec.model_validate(body), body["entry_deadline"] + delta)
        assert expired == (delta >= 0)
        assert row.state == ("expired" if delta >= 0 else "approved")
        assert not db.scalar(select(m.Command))


def test_workflow_stop_before_any_submission_is_terminal(database, account_id):
    from alerts.trading import workflow, workflow_actions

    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_deferred(db, acct, pending_spec())
        start_deferred(db, acct, draft)
        gate = workflow_actions.record(db, db.get(m.Plan, draft["id"]), started_version=1)
        service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=draft["id"],
            version=1, control="stop_management", idempotency_key="stop"))
        db.flush()
        w = workflow.read(db, acct)[0]["workflow"]
        assert (w["group"], w["outcome"]) == ("ended", "user_stopped")
        with pytest.raises(CapabilityError):
            service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=draft["id"],
                version=1, control="activate", control_seq=gate.sequence, idempotency_key="retry"))
        assert not db.scalar(select(m.Command))


@pytest.mark.parametrize("reason,expected", [("MT4 error 147","entry_refused"), ("MT4 error 138","rejected"), ({},"rejected"), ([],"rejected")])
def test_pending_journal_rejection_outcome(database, account_id, reason, expected):
    from alerts.trading import workflow

    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_deferred(db, acct, pending_spec())
        start_deferred(db, acct, draft)
        management.tick(db, acct)
        opening = bridge.dispatch(db, acct, 1)
        bridge.receipt(db, acct, 1, s.Receipt(command_id=opening["command_id"], state="rejected",
            evidence=dict(reason=reason, intent_hash=opening["intent_hash"], journal_recovered=True, order=None)))
        db.flush()
        management.tick(db, acct)
        db.flush()
        w = workflow.read(db, acct)[0]["workflow"]
        assert w["phase"] == expected
        assert w["group"] == "processing"
        assert not bridge.dispatch(db, acct, 1)


@pytest.mark.parametrize("closed", [False, True])
def test_watch_append_r_after_pending_fill(database, account_id, tmp_path, monkeypatch, closed):
    from copy import deepcopy
    from decimal import Decimal

    terminal = MockTerminal(tmp_path / "filled.db", snapshot().model_dump())
    body = pending_spec()
    body["steps"] = body["steps"][:1]
    entry = body["steps"][0]["intent"]
    entry.pop("tp")
    entry.update(lots="0.03")
    pid = activate_pending(database, account_id, terminal, body)["id"]
    roundtrip(database, account_id, terminal)
    for name in ("oms_watch_accounts", "oms_touch_accounts"):
        monkeypatch.setattr(settings, name, frozenset({account_id}))
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, pid)
        candidate = deepcopy(db.get(m.Revision, (pid, 1)).spec)
        candidate.update(management_end="until_flat", expires_at=None)
        for n in range(1, 5):
            step = steps()[1 if n == 1 else 3]
            step["id"] = f"r{n}"
            step["condition"]["threshold"] = str(n)
            step["intent"]["max_loss_usd"] = entry["max_loss_usd"]
            if n in (2, 3):
                step["intent"]["original_fraction"] = "1/3"
            if n == 4:
                step["intent"].pop("original_fraction")
                step["intent"]["close_remaining"] = True
            candidate["steps"].append(step)
        request = s.SavePlan(account_id=account_id, plan_id=pid, expected_version=1,
                             idempotency_key="append", spec=candidate)
        with pytest.raises(CapabilityError) as exc:
            service.save_plan(db, acct, request)
        assert exc.value.code == "DEPENDENCY_PENDING"
        snap = terminal.snapshot()
        snap["orders"][0].update(status="position", order_type="sell")
        snap.update(sequence=acct.sequence + 1, captured_at=now_ms())
        terminal.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
        terminal.db.commit()
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        saved = service.save_plan(db, acct, request)
        quote(acct, "1.10000")
        if closed:
            acct.snapshot["quotes"]["EURUSD"]["observed_at"] -= 60000
        check = service.preview(db, acct, plan)
        if closed:
            assert check["deferred_levels"] == ["r1", "r2", "r3", "r4"]
            assert not check["immediate"]
            quote(acct, "1.10000")
            assert service.preview(db, acct, plan)["review_digest"] != check["review_digest"]
            acct.snapshot["quotes"]["EURUSD"]["observed_at"] -= 60000
        assert not check["issues"]
        assert [Decimal(x["lots"]) for x in check["steps"][2:]] == [Decimal("0.01")] * 3
        service.apply_plan(db, acct, s.ApplyPlan(account_id=acct.id, plan_id=pid, version=2,
            approved_version=1, digest=saved["digest"], review_digest=check["review_digest"],
            idempotency_key="apply-r"))
        if closed:
            from alerts.trading import workflow, workflow_issues, broker_sessions
            from alerts.storage import Preference
            management.tick(db, acct)
            db.flush()
            at = now_ms()
            gap = dict(id="weekend", version=2, reason="QUOTE_STALE", since=at - 3600000)
            db.merge(Preference(key="oms.watch_gaps." + acct.id, value={pid: gap}))
            db.flush()
            with monkeypatch.context() as sessions:
                for market, expected in [("waiting", "QUOTE_STALE"), ("closed", "MARKET_CLOSED")]:
                    sessions.setattr(broker_sessions, "status", lambda *_: {"phase": market})
                    w = workflow.read(db, acct, pid, sample=at)[0]["workflow"]
                    assert w["group"] == "watching" and w["running"] and w["reason_code"] == expected
                    assert (w["phase"] == "reconnecting") == (market == "waiting")
                    assert w["watch_gap"] == gap
                workflow_issues.scan(db, acct, at)
            quote(acct, "1.10000")
            instruments = acct.snapshot["instruments"]
            acct.snapshot = {**acct.snapshot, "instruments": [
                dict(item, trade_allowed=False) for item in instruments]}
            management.tick(db, acct)
            acct.snapshot = {**acct.snapshot, "instruments": instruments}
        assert len(list(db.scalars(select(m.Command)))) == 1
    for n in range(1, 5):
        with database.begin() as db:
            acct = service.account(db, account_id)
            quote(acct, str(Decimal("1.10200") - Decimal("0.002") * n))
            management.tick(db, acct)
        frame, _ = roundtrip(database, account_id, terminal)
        payload = frame["payload"]
        if n == 1:
            assert payload["action"] == "modify" and Decimal(payload["sl"]) == Decimal("1.102")
        else:
            assert payload["action"] == "close" and Decimal(payload["lots"]) == Decimal("0.01")
    assert not terminal.snapshot()["orders"]
    terminal.close()
