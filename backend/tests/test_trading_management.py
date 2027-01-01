"""Synthetic broker round trips, original shares, restart and manual conflicts."""

from copy import deepcopy
from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import bridge, management, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.conditions import atr_threshold, crossing, freeze_observed_root
from alerts.trading.domain import order_hash
from sqlalchemy import select
from test_trading_commands import approved, intent, snapshot

from adapters.mt4.agent.journal import Journal
from adapters.mt4.agent.mock import MockTerminal


@pytest.fixture
def account_id(database):
    snap = snapshot()
    with database.begin() as db:
        account = m.Account(
            identity=snap.identity.model_dump(),
            token_hash=bridge.digest_token("test-token"),
            enabled=True,
            snapshot=snap.model_dump(),
            observed_at=now_ms(),
            generation=1,
            sequence=1,
        )
        db.add(account)
        db.flush()
        return account.id


def roundtrip(factory, aid, terminal):
    with factory.begin() as db:
        frame = bridge.dispatch(db, service.account(db, aid), 1)
    assert frame
    receipt = terminal.execute(frame)
    with factory.begin() as db:
        acct = service.account(db, aid)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
        snap = terminal.snapshot()
        snap["sequence"] = acct.sequence + 1
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
    return frame, receipt


@pytest.mark.parametrize("order_type", ["buy", "sell", "buy_limit", "sell_limit", "buy_stop", "sell_stop"])
def test_six_order_types_persist_and_replay_no_new_order(database, account_id, tmp_path, order_type):
    terminal = MockTerminal(tmp_path / "terminal.db", snapshot().model_dump())
    buy = order_type.startswith("buy")
    price = {"buy": "1.10010", "sell": "1.10000", "buy_limit": "1.09900", "sell_limit": "1.10100",
             "buy_stop": "1.10100", "sell_stop": "1.09900"}[order_type]
    with database.begin() as db:
        acct = service.account(db, account_id)
        q = s.SavePlan(account_id=acct.id, expected_version=0, idempotency_key="save",
            spec={"title": "six types", "expires_at": now_ms() + 300_000, "max_account_risk_usd": "400",
                  "steps": [{"id": "entry", "intent": intent(order_type=order_type, price=price,
                          sl="1.09000" if buy else "1.11000", tp="1.12000" if buy else "1.08000")} ]})
        p = service.idempotent(db, acct, q, service.save_plan)
        service.idempotent(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=p["id"], version=1,
            digest=p["digest"], idempotency_key="approve"), service.approve_plan)
        service.submit_command(db, acct, s.SubmitCommand(account_id=acct.id, plan_id=p["id"], version=1,
            step_id="entry", idempotency_key="execute"))
    frame, receipt = roundtrip(database, account_id, terminal)
    assert receipt["evidence"]["order"]["status"] == ("position" if order_type in {"buy", "sell"} else "pending")
    terminal.close()
    recovered = MockTerminal(tmp_path / "terminal.db", snapshot().model_dump())
    assert recovered.execute(frame) == receipt
    assert len(recovered.snapshot()["orders"]) == 1
    recovered.close()


def test_original_halves_consume_full_original_in_any_order(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    with database.begin() as db:
        acct = service.account(db, account_id)
        management_intent = {k: v for k, v in intent().items() if k in {"symbol", "rule_version", "max_spread", "max_deviation", "max_loss_usd"}}
        management_intent.update(action="close", position_step="entry", original_fraction="0.5")
        p = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0, idempotency_key="save",
            spec={"title": "original halves", "expires_at": now_ms() + 300_000, "max_account_risk_usd": "400",
                  "steps": [{"id": "entry", "intent": intent()}, {"id": "B", "after": "entry", "intent": management_intent},
                            {"id": "A", "after": "entry", "intent": management_intent}]}))
        service.approve_plan(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=p["id"], version=1, digest=p["digest"], idempotency_key="approve"))
        service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=p["id"], version=1, control="activate", idempotency_key="activate"))
    for _ in range(3):
        with database.begin() as db:
            management.tick(db, service.account(db, account_id))
        roundtrip(database, account_id, terminal)
    with database.begin() as db:
        commands = list(db.scalars(select(m.Command).where(m.Command.account_id == account_id)))
        assert len(commands) == 3
        assert [c.payload["lots"] for c in commands if c.payload["action"] == "close"] == ["0.05", "0.05"]
    assert terminal.snapshot()["orders"] == []
    terminal.close()


@pytest.mark.parametrize("preserve_ticket", [True, False])
def test_three_partial_closes_follow_every_receipt(database, account_id, tmp_path, preserve_ticket):
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump(), preserve_ticket=preserve_ticket)
    with database.begin() as db:
        acct = service.account(db, account_id)
        close = {k: v for k, v in intent().items() if k in
                 {"symbol", "rule_version", "max_spread", "max_deviation", "max_loss_usd"}}
        close.update(action="close", position_step="entry", original_fraction="0.25")
        p = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0, idempotency_key="save",
            spec={"title": "quarters", "expires_at": now_ms() + 300_000, "max_account_risk_usd": "400",
                  "steps": [{"id": "entry", "intent": intent(lots="0.12")}]+[
                      {"id": f"exit{i}", "after": "entry", "intent": close} for i in range(4)]}))
        service.approve_plan(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=p["id"], version=1,
            digest=p["digest"], idempotency_key="approve"))
        service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=p["id"], version=1,
            control="activate", idempotency_key="activate"))
    for _ in range(5):
        with database.begin() as db:
            management.tick(db, service.account(db, account_id))
        roundtrip(database, account_id, terminal)
    assert terminal.snapshot()["orders"] == []
    terminal.close()


def test_agent_durable_handoff_and_broker_lost_receipt(tmp_path):
    journal = Journal(tmp_path / "agent.db")
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    from adapters.mt4.agent.journal import digest
    frame = {"command_id": "uuid", "intent_hash": digest(intent()), "payload": intent(),
             "identity": snapshot().identity.model_dump(), "expires_at": now_ms() + 30_000}
    assert journal.receive(frame)
    receipt = terminal.execute(frame)
    # Receipt is lost; restart all local state before any acknowledgement.
    journal.close()
    terminal.close()
    journal = Journal(tmp_path / "agent.db")
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    assert not journal.receive(frame)
    assert terminal.query("uuid") == receipt
    assert len(terminal.snapshot()["orders"]) == 1
    journal.close()
    terminal.close()


def test_atr_shift_restart_gap_and_future_root():
    assert atr_threshold("100", "10", "below") == "97.0"
    a = {"price": "98", "threshold": "97", "threshold_version": "h4-1", "observed_at": 1000}
    b = {"price": "96", "threshold": "97", "threshold_version": "h4-1", "observed_at": 2000}
    assert crossing(a, b, "cross_below")
    assert not crossing(a, {**b, "threshold_version": "h4-2"}, "cross_below")
    assert not crossing(None, b, "cross_below")
    assert not crossing(a, {**b, "observed_at": 30_000}, "cross_below")
    sample = {"source_id": "self-built", "revision": "frozen", "h4_start": 0, "observed_at": 1000,
              "low": "90", "high": "110"}
    assert freeze_observed_root(sample, 1100)["low"] == "90"
    with pytest.raises(ValueError):
        freeze_observed_root(sample, 900)


def test_missing_ticket_does_not_mean_closed(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        q = approved(db, acct)
        command = service.submit_command(db, acct, q)
        bridge.dispatch(db, acct, 1)
        acct.snapshot = deepcopy(acct.snapshot)
        # A complete empty order traversal still cannot resolve an uncertain OrderSend.
        assert service.get_command(db, acct, command["id"])["state"] == "dispatched"


def test_file_terminal_has_one_process_owner_and_keeps_ticket_precondition(tmp_path):
    import json

    from adapters.mt4.agent.files import FileTerminal

    snap = snapshot().model_dump()
    (tmp_path / 'snapshot.json').write_text(json.dumps(snap))
    terminal = FileTerminal(tmp_path, snap['identity'])
    with pytest.raises(ValueError, match='Another bridge agent'):
        FileTerminal(tmp_path, snap['identity'])
    frame = {'identity': snap['identity'], 'payload': {**intent(action='modify'), 'ticket': 'missing',
             'expected_order_hash': 'a' * 64}}
    with pytest.raises(ValueError, match='order changed'):
        terminal.execute(frame)
    assert not (tmp_path / 'command.tsv').exists()
    terminal.lock.close()


@pytest.mark.parametrize('filled', [False, True])
def test_expiry_cancels_pending_but_preserves_filled_position(database, account_id, tmp_path, monkeypatch, filled):
    terminal = MockTerminal(tmp_path / 'broker.db', snapshot().model_dump())
    expiry = now_ms() + 60000
    cancel = {k: v for k, v in intent().items() if k in
              {'symbol', 'rule_version', 'max_spread', 'max_deviation', 'max_loss_usd'}}
    cancel.update(action='cancel', position_step='entry')
    with database.begin() as db:
        acct = service.account(db, account_id)
        p = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0, idempotency_key='save',
            spec={'title': 'expiry', 'expires_at': expiry, 'max_account_risk_usd': '400', 'steps': [
                {'id': 'entry', 'intent': intent(order_type='buy_limit', price='1.09900')},
                {'id': 'cancel', 'after': 'entry', 'condition': {'kind': 'expiry'}, 'intent': cancel}]}))
        service.approve_plan(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=p['id'], version=1,
            digest=p['digest'], idempotency_key='approve'))
        service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=p['id'], version=1,
            control='activate', idempotency_key='activate'))
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    monkeypatch.setattr(management, 'now_ms', lambda: expiry + 1)
    monkeypatch.setattr(service, 'now_ms', lambda: expiry + 1)
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.observed_at = expiry
        acct.snapshot = deepcopy(acct.snapshot)
        acct.snapshot['captured_at'] = expiry
        acct.snapshot['quotes']['EURUSD']['observed_at'] = expiry
        if filled:
            acct.snapshot['orders'][0].update(status='position', order_type='buy')
        management.tick(db, acct)
        cancellation = db.scalar(select(m.Command).where(m.Command.step_id == 'cancel'))
        assert (cancellation is None) == filled
        if filled:
            assert db.get(m.Plan, p['id']).state == 'expired'
            assert acct.snapshot['orders'][0]['status'] == 'position'
            with pytest.raises(CapabilityError, match='exposure'):
                service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=p['id'], version=1,
                    control='archive', idempotency_key='archive'))
    terminal.close()


def test_failed_expiry_cancel_stops_with_unresolved_evidence(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        q = approved(db, acct)
        p = db.get(m.Plan, q.plan_id)
        rev = db.get(m.Revision, (p.id, 1))
        cancel = {k: v for k, v in intent().items() if k in
                  {'symbol', 'rule_version', 'max_spread', 'max_deviation', 'max_loss_usd'}}
        cancel.update(action='cancel', position_step='entry')
        rev.spec = {**rev.spec, 'expires_at': now_ms() - 1, 'steps': [*rev.spec['steps'],
                    {'id': 'cancel', 'after': 'entry', 'condition': {'kind': 'expiry'}, 'intent': cancel}]}
        p.state = 'active'
        db.add(m.Command(id='failed-cancel', account_id=acct.id, plan_id=p.id, version=1, step_id='cancel',
                         request_id='cancel', intent_hash='a' * 64, payload=cancel, state='rejected', expires_at=now_ms()))
        db.flush()
        management.tick(db, acct)
        assert p.state == 'stopped'
        fact = db.scalar(select(m.Event).where(m.Event.kind == 'management_blocked'))
        assert fact.payload['unresolved_pending_order'] is True
        assert not db.scalar(select(m.Event).where(m.Event.kind == 'plan_expired'))


@pytest.mark.parametrize('was_pending', [False, True])
def test_archive_requires_positive_history_when_broker_closed_outside_module(database, account_id, tmp_path, was_pending):
    terminal = MockTerminal(tmp_path / 'broker.db', snapshot().model_dump())
    with database.begin() as db:
        acct = service.account(db, account_id)
        q = approved(db, acct)
        if was_pending:
            rev = db.get(m.Revision, (q.plan_id, 1))
            step = {**rev.spec['steps'][0], 'intent': intent(order_type='buy_limit', price='1.09900')}
            rev.spec = {**rev.spec, 'steps': [step]}
        service.submit_command(db, acct, q)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        closed = {**acct.snapshot['orders'][0], 'status': 'closed', 'order_type': 'buy'}
        acct.snapshot = {**acct.snapshot, 'orders': []}
        query = s.ControlPlan(account_id=acct.id, plan_id=q.plan_id, version=1,
                              control='archive', idempotency_key='archive')
        with pytest.raises(CapabilityError, match='missing ticket is insufficient'):
            service.control_plan(db, acct, query)
        acct.snapshot = {**acct.snapshot, 'history': [closed]}
        assert service.control_plan(db, acct, query)['state'] == 'archived'
    terminal.close()


@pytest.mark.parametrize('preserve_ticket', [False, True])
def test_archive_partial_remainder_closed_by_broker(database, account_id, tmp_path, preserve_ticket):
    terminal = MockTerminal(tmp_path / 'broker.db', snapshot().model_dump(), preserve_ticket=preserve_ticket)
    with database.begin() as db:
        acct = service.account(db, account_id)
        q = approved(db, acct)
        rev = db.get(m.Revision, (q.plan_id, 1))
        close = {k: v for k, v in intent().items() if k in {'symbol', 'rule_version', 'max_spread', 'max_deviation', 'max_loss_usd'}}
        close.update(action='close', position_step='entry', original_fraction='0.5')
        rev.spec = {**rev.spec, 'steps': [*rev.spec['steps'], {'id': 'half', 'after': 'entry', 'intent': close}]}
        service.submit_command(db, acct, q)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        service.submit_command(db, acct, s.SubmitCommand(account_id=acct.id, plan_id=q.plan_id, version=1,
            step_id='half', idempotency_key='half'))
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        remaining = {**acct.snapshot['orders'][0], 'status': 'closed', 'broker_time': 'later'}
        acct.snapshot = {**acct.snapshot, 'orders': []}
        review = service.plan_view(db, db.get(m.Plan, q.plan_id))["broker_review"]
        assert remaining["ticket"] in review["unmatched_tickets"]
        assert Decimal(review["quantity_difference"][remaining["ticket"]]) == Decimal("0.05")
        query = s.ControlPlan(account_id=acct.id, plan_id=q.plan_id, version=1, control='archive', idempotency_key='archive')
        with pytest.raises(CapabilityError, match='missing ticket is insufficient'):
            service.control_plan(db, acct, query)
        acct.snapshot = {**acct.snapshot, 'history': [*acct.snapshot['history'], remaining]}
        assert service.control_plan(db, acct, query)['state'] == 'archived'
    terminal.close()


@pytest.mark.parametrize("stale_cancel", [False, True])
@pytest.mark.parametrize("order_type,price,new_price", [
    ("buy_limit", "1.09800", "1.09700"),
    ("sell_limit", "1.10200", "1.10300"),
    ("buy_stop", "1.10200", "1.10300"),
    ("sell_stop", "1.09800", "1.09700"),
])
def test_managed_pending_modify_preserves_protection_then_cancels(
    database, account_id, tmp_path, order_type, price, new_price, stale_cancel
):
    terminal = MockTerminal(tmp_path / "pending.db", snapshot().model_dump())
    buy = order_type.startswith("buy")
    protection = {"sl": "1.09000" if buy else "1.11000", "tp": "1.12000" if buy else "1.08000"}
    base = {k: v for k, v in intent().items() if k in
            {"symbol", "rule_version", "max_spread", "max_deviation", "max_loss_usd"}}
    with database.begin() as db:
        acct = service.account(db, account_id)
        p = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="save-pending", spec={"title": "pending lifecycle",
                "expires_at": now_ms() + 300_000, "max_account_risk_usd": "400", "steps": [
                    {"id": "entry", "intent": intent(order_type=order_type, price=price, **protection)},
                    {"id": "modify", "after": "entry", "intent": {**base, "action": "modify",
                        "position_step": "entry", "price": new_price}},
                    {"id": "cancel", "after": "modify", "intent": {**base, "action": "cancel",
                        "position_step": "entry"}},
                ]}))
        service.approve_plan(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=p["id"],
            version=1, digest=p["digest"], idempotency_key="approve-pending"))
    for step in ("entry", "modify", "cancel"):
        with database.begin() as db:
            service.submit_command(db, service.account(db, account_id), s.SubmitCommand(
                account_id=account_id, plan_id=p["id"], version=1, step_id=step, idempotency_key=step))
        if step == "cancel" and stale_cancel:
            with database.begin() as db:
                frame = bridge.dispatch(db, service.account(db, account_id), 1)
            receipt = terminal.execute(frame)
            stale = deepcopy(receipt)
            stale["evidence"]["order"]["status"] = "pending"
            with database.begin() as db:
                acct = service.account(db, account_id)
                bridge.receipt(db, acct, 1, s.Receipt.model_validate(stale))
                command = db.get(m.Command, frame["command_id"])
                assert command.state == "unknown"
                assert command.result["confirmation_violations"] == ["cancellation_not_confirmed"]
                with pytest.raises(CapabilityError, match="frozen"):
                    service.account(db, account_id, write=True)
            # A durable query returns final broker history for the SAME UUID;
            # recovery changes no intent and never invokes OrderDelete again.
            receipt = terminal.query(frame["command_id"])
            with database.begin() as db:
                acct = service.account(db, account_id)
                bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
                current = terminal.snapshot()
                current["sequence"] = acct.sequence + 1
                bridge.sync(db, acct, 1, s.Snapshot.model_validate(current))
                assert db.get(m.Command, frame["command_id"]).state == "succeeded"
        else:
            frame, receipt = roundtrip(database, account_id, terminal)
        assert receipt["state"] == "succeeded"
        if step == "modify":
            assert "sl" not in frame["payload"] and "tp" not in frame["payload"]
            order = receipt["evidence"]["order"]
            assert order["open_price"] == new_price and order["status"] == "pending"
            assert {k: order[k] for k in protection} == protection
    assert terminal.snapshot()["orders"] == []
    with database.begin() as db:
        result = service.control_plan(db, service.account(db, account_id), s.ControlPlan(
            account_id=account_id, plan_id=p["id"], version=1, control="archive", idempotency_key="archive"))
        assert result["state"] == "archived"
    terminal.close()


def managed_exit(**changes):
    base = {k: v for k, v in intent().items() if k in
            {"symbol", "rule_version", "max_spread", "max_deviation", "max_loss_usd"}}
    return {**base, "action": "close", "position_step": "entry", **changes}


@pytest.mark.parametrize("policy,allowed", [("skip_entry", False), ("close_remaining", True)])
def test_minimum_lot_half_needs_approved_fallback(database, account_id, tmp_path, policy, allowed):
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    with database.begin() as db:
        a = service.account(db, account_id)
        plan = service.save_plan(db, a, s.SavePlan(account_id=a.id, expected_version=0, idempotency_key="save",
            spec={"title": "minimum", "expires_at": now_ms() + 60_000, "max_account_risk_usd": "400",
                  "steps": [{"id": "entry", "intent": intent(lots="0.01")}, {"id": "half",
                    "intent": managed_exit(original_fraction="0.5", small_share_policy=policy)}]}))
        issues = service.preview(db, a, db.get(m.Plan, plan["id"]))["issues"]
        assert ("SHARE_UNEXECUTABLE" not in issues) == allowed
        if allowed:
            service.approve_plan(db, a, s.ApprovePlan(account_id=a.id, plan_id=plan["id"], version=1,
                                 digest=plan["digest"], idempotency_key="approve"))
    if allowed:
        for step in ("entry", "half"):
            with database.begin() as db:
                a = service.account(db, account_id)
                service.submit_command(db, a, s.SubmitCommand(account_id=a.id, plan_id=plan["id"], version=1,
                                       step_id=step, idempotency_key=step))
            frame, receipt = roundtrip(database, account_id, terminal)
            assert frame["payload"]["lots"] == "0.01" and receipt["state"] == "succeeded"
    terminal.close()


@pytest.mark.parametrize("rest_first", [False, True])
def test_simultaneous_target_and_drawing_recheck_quantity(database, account_id, tmp_path, rest_first, monkeypatch):
    from alerts.storage import ChartAlert, ChartAlertVersion, SignalRow

    rows = [{"start":t, "end":t+1, "complete":True} for t in (1, 2)]
    monkeypatch.setattr("alerts.chart_alert_worker.stored_rows", lambda *args: (rows, {}))
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    with database.begin() as db:
        a = service.account(db, account_id)
        alert = ChartAlert(name="line", request_id="line", request_hash="1"*64, effective_at=now_ms())
        db.add(alert)
        db.flush()
        line_id = alert.id
        db.add(ChartAlertVersion(alert_id=line_id, version=1, effective_at=now_ms(), market_identity={"symbol":"EURUSD"},
            config={"instrument":"test-eurusd","timeframe":"H4","association":{"object_kind":"drawing"}, "mode":"intrabar", "condition":{"relation":"cross_down",
                    "left":{"kind":"price"}, "right":{"line":{"points":[{"time":1}, {"time":2}]}}}}))
        exits = [{"id":"half", "condition":{"kind":"cross_above", "threshold":"1.10005"},
                  "intent":managed_exit(original_fraction="0.5")}, {"id":"rest", "condition":{"kind":"drawing_cross",
                  "source":"chart_alert_v1", "drawing":{"alert_id":line_id, "version":1, "mode":"intrabar"}},
                  "intent":managed_exit(close_remaining=True)}]
        plan = service.save_plan(db, a, s.SavePlan(account_id=a.id, expected_version=0, idempotency_key="save",
            spec={"title":"two exits", "expires_at":now_ms()+90_000, "max_account_risk_usd":"400",
                  "steps":[{"id":"entry", "intent":intent(lots="0.02")}, *(exits[::-1] if rest_first else exits)]}))
        rows[-1]["complete"] = False
        assert "DRAWING_BINDING_CHANGED" in service.preview(db, a, db.get(m.Plan, plan["id"]))["issues"]
        rows[-1]["complete"] = True
        service.approve_plan(db, a, s.ApprovePlan(account_id=a.id, plan_id=plan["id"], version=1,
                             digest=plan["digest"], idempotency_key="approve"))
        service.control_plan(db, a, s.ControlPlan(account_id=a.id, plan_id=plan["id"], version=1,
                             control="activate", idempotency_key="activate"))
        management.tick(db, a)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        a = service.account(db, account_id)
        entry = db.scalar(select(m.Command))
        for timestamp, version in [(entry.updated_at-1, 1), (now_ms(), 2)]:
            db.add(SignalRow(chart_alert_id=line_id, occurred_at=timestamp, direction="down", instrument_id="EURUSD",
                             price=1, threshold=1, reason="line", evidence={"rule_version":version,"price":"1","threshold":"1"}))
        management.tick(db, a)
        assert len(list(db.scalars(select(m.Command)))) == 1
    with database.begin() as db:
        a = service.account(db, account_id)
        db.add(SignalRow(chart_alert_id=line_id, occurred_at=now_ms(), direction="down", instrument_id="EURUSD",
                         price=1, threshold=1, reason="line", evidence={"rule_version":1,"price":"1","threshold":"1"}))
        a.snapshot = deepcopy(a.snapshot)
        a.snapshot["quotes"]["EURUSD"].update(bid="1.10010", ask="1.10020", observed_at=now_ms())
        management.tick(db, a)
    frame, _ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["lots"] == ("0.02" if rest_first else "0.01")
    with database.begin() as db:
        a = service.account(db, account_id)
        management.tick(db, a)
        assert db.get(m.Plan, plan["id"]).state == "active"
    if not rest_first:
        frame, _ = roundtrip(database, account_id, terminal)
        assert frame["payload"]["lots"] == "0.01"
    assert not terminal.snapshot()["orders"]
    terminal.close()


def test_widened_protection_blocks_new_entry_on_other_plan(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    with database.begin() as db:
        a = service.account(db, account_id)
        q = approved(db, a)
        service.submit_command(db, a, q)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        a = service.account(db, account_id)
        snap = terminal.snapshot()
        snap["sequence"] = a.sequence + 1
        snap["orders"][0]["sl"] = "1.08999"
        bridge.sync(db, a, 1, s.Snapshot.model_validate(snap))
        assert a.snapshot["protection_conflicts"]
        assert db.scalar(select(m.Event).where(m.Event.kind == "protection_changed"))
        assert "PROTECTION_CHANGED" in service.preview(db, a, db.get(m.Plan, q.plan_id))["issues"]
    terminal.close()


def test_entry_cutoff_enforced_in_manual_submit_dispatch_and_worker(database, account_id, monkeypatch):
    with database.begin() as db:
        a = service.account(db, account_id)
        q = approved(db, a)
        row = db.get(m.Plan, q.plan_id)
        rev = db.get(m.Revision, (row.id, 1))
        cutoff = now_ms() + 1000
        rev.spec = {**rev.spec, "entry_deadline": cutoff}
        row.state = "active"
        cmd = service.submit_command(db, a, q)
        assert cmd["expires_at"] == cutoff
        for module in (service, management, bridge):
            monkeypatch.setattr(module, "now_ms", lambda: cutoff)
        assert bridge.dispatch(db, a, 1) is None
        assert service.get_command(db, a, cmd["id"])["state"] == "expired"
        with pytest.raises(CapabilityError) as error:
            service.submit_command(db, a, q.model_copy(update={"idempotency_key":"late"}))
        assert error.value.code == "ENTRY_DEADLINE"
        management.tick(db, a)
        assert row.state == "active"


def test_same_ticket_ea_receipt_and_late_history(database, account_id, tmp_path):
    from alerts.trading.reconciliation import broker_review, record_snapshot

    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump(), preserve_ticket=True)
    with database.begin() as db:
        a = service.account(db, account_id)
        q = approved(db, a)
        rev = db.get(m.Revision, (q.plan_id, 1))
        rev.spec = {**rev.spec, "steps":[*rev.spec["steps"], {"id":"half", "intent":managed_exit(original_fraction="0.5")}]}
        service.submit_command(db, a, q)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        a = service.account(db, account_id)
        service.submit_command(db, a, q.model_copy(update={"step_id":"half","idempotency_key":"half"}))
        frame = bridge.dispatch(db, a, 1)
    receipt = terminal.execute(frame)
    # The real EA returns the remaining position in both fields on a same-ticket partial close.
    receipt["evidence"]["order"] = receipt["evidence"]["remaining_order"]
    with database.begin() as db:
        a = service.account(db, account_id)
        bridge.receipt(db, a, 1, s.Receipt(**receipt))
        snap = terminal.snapshot()
        snap["sequence"] = a.sequence + 1
        assert len(snap["history"]) == 1
        first = {**snap["history"][0], "broker_time":"2026.12.07 19:00:00", "close_price":"1.10200"}
        snap["history"] = []
        bridge.sync(db, a, 1, s.Snapshot(**snap))
        commands = list(db.scalars(select(m.Command)))
        assert broker_review(a, commands)["quantity_difference"] == {}
        last = {**first,"broker_time":"2026.12.07 19:01:00","close_price":"1.10100"}
        snap.update(orders=[],history=[last])
        record_snapshot(db, a, snap)
        assert db.scalar(select(m.Event.id).where(m.Event.kind=="broker_exit_observed"))
        snap["history"] = [last,first]
        for _ in range(2):
            record_snapshot(db, a, snap)
        closed = db.scalars(select(m.Event).where(m.Event.kind=="broker_ticket_closed")).all()
        assert len(closed)==1 and closed[0].payload["order"]["close_price"]=="1.10100"
        same_second = {**first, "close_price":"1.10090"}
        a.snapshot={**snap,"history":[first,same_second]}
        assert len(broker_review(a, commands)["history"])==2
        assert not broker_review(a, commands)["quantity_difference"]
    terminal.close()


@pytest.mark.parametrize("fee_policy", [False, True])
def test_pending_step_matches_approved_fee_basis(database, account_id, tmp_path, fee_policy):
    from alerts.trading.reconciliation import snapshot_exposure

    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    with database.begin() as db:
        a = service.account(db, account_id)
        q = approved(db, a)
        rev = db.get(m.Revision, (q.plan_id, 1))
        pending = intent(order_type="buy_stop", price="1.10100", sl="1.09773",
                         lots="0.03", max_loss_usd="10")
        rev.spec = {**rev.spec, "steps": [{"id": "entry", "intent": pending}]}
        service.submit_command(db, a, q)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        a = service.account(db, account_id)
        snap = terminal.snapshot()
        order = snap["orders"][0]
        ticket = order["ticket"]
        if fee_policy:
            rev = db.get(m.Revision, (q.plan_id, 1))
            rev.spec = {**rev.spec, "entry_policy": {"mode": "touch_v1", "parts": 1}}
        order.update(order_type="buy", status="position", commission="-0.24")
        snap["sequence"] = a.sequence + 1
        bridge.sync(db, a, 1, s.Snapshot(**snap))
        assert snapshot_exposure(a.snapshot, a.id)[0][ticket] == Decimal("10.05")
        if fee_policy:
            assert a.snapshot["protection_conflicts"][ticket]["reason"] == "fill_exceeds_step_budget"
        else:
            assert ticket not in a.snapshot.get("protection_conflicts", {})
    terminal.close()


@pytest.mark.parametrize("mode", ["gap", "repriced", "in_flight", "account", "unverified"])
def test_gap_fill_above_budget_pauses_new_entries_and_preserves_actual_entry(database, account_id, tmp_path, mode):
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    with database.begin() as db:
        a = service.account(db, account_id)
        q = approved(db, a)
        rev = db.get(m.Revision, (q.plan_id,1))
        pending = intent(order_type="buy_stop",price="1.10100",sl="1.10000",max_loss_usd="50" if mode in {"repriced", "account"} else "12")
        rev.spec = {**rev.spec,"steps":[{"id":"entry","intent":pending}]}
        if mode == "account":
            rev.spec = {**rev.spec, "max_account_risk_usd": "20"}
        service.submit_command(db,a,q)
    roundtrip(database,account_id,terminal)
    filled_price = "1.10200"
    if mode in {"repriced", "in_flight"}:
        with database.begin() as db:
            a = service.account(db, account_id)
            current = a.snapshot["orders"][0]
            service.control_plan(db, a, s.ControlPlan(account_id=a.id, plan_id=q.plan_id, version=1,
                control="stop_management", idempotency_key="stop-original"))
            modify = {k: intent()[k] for k in ("symbol", "rule_version", "max_spread", "max_deviation")}
            modify.update(action="modify", ticket=current["ticket"], expected_order_hash=order_hash(current),
                          price="1.10060", sl="1.09960", max_loss_usd="12")
            plan = service.save_plan(db, a, s.SavePlan(account_id=a.id, expected_version=0, idempotency_key="reprice",
                spec={"title": "Reprice pending order", "expires_at": now_ms()+300_000, "max_account_risk_usd": "400",
                      "steps": [{"id": "reprice", "intent": modify}]}))
            service.approve_plan(db, a, s.ApprovePlan(account_id=a.id, plan_id=plan["id"], version=1,
                digest=plan["digest"], idempotency_key="approve-reprice"))
            service.submit_command(db, a, s.SubmitCommand(account_id=a.id, plan_id=plan["id"], version=1,
                step_id="reprice", idempotency_key="submit-reprice"))
        if mode == "repriced":
            _, receipt = roundtrip(database, account_id, terminal)
            assert receipt["state"] == "succeeded"
            # The fill is below the original buy stop but exceeds the newer 12 USD budget.
            filled_price = "1.10090"
        else:
            with database.begin() as db:
                frame = bridge.dispatch(db, service.account(db, account_id), 1)
                assert frame["payload"]["action"] == "modify"
    with database.begin() as db:
        a=service.account(db,account_id)
        snap=terminal.snapshot()
        if mode == "account":
            filled_price = "1.10140"
            snap["orders"].append({**snap["orders"][0], "ticket":"99", "open_price":"1.10100",
                                   "order_type":"buy", "status":"position", "comment":None})
        snap["orders"][0].update(order_type="buy",status="position",open_price=filled_price)
        if mode == "unverified":
            snap["orders"][0]["comment"] = None
        snap["sequence"]=a.sequence+1
        bridge.sync(db,a,1,s.Snapshot(**snap))
        entry=db.scalar(select(m.Command).where(m.Command.plan_id==q.plan_id))
        if mode != "unverified":
            assert management.filled_order(db,a,entry)["open_price"]==filled_price
        else:
            assert db.scalar(select(m.Position.id)) is None
        ticket=snap["orders"][0]["ticket"]
        reason = {"account":"fill_exceeds_account_budget", "unverified":"fill_identity_unverified"}.get(mode,"fill_exceeds_step_budget")
        assert a.snapshot["protection_conflicts"][ticket]["reason"]==reason
        if mode == "in_flight":
            bridge.receipt(db,a,1,s.Receipt(command_id=frame["command_id"],state="rejected",evidence={}))
            snap["sequence"] += 1
            bridge.sync(db,a,1,s.Snapshot(**snap))
            assert a.snapshot["protection_conflicts"][ticket]["reason"]==reason
        assert "PROTECTION_CHANGED" in service.preview(db,a,db.get(m.Plan,q.plan_id))["issues"]
    terminal.close()
