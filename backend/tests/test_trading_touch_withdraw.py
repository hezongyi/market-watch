"""No cancelled intent can restart a batch or abandon a live sibling."""

import pytest
from alerts.config import settings
from alerts.trading import (
    bridge,
    entry_signal,
    managed_exit,
    service,
    trend_pending,
    workflow,
    workflow_actions,
)
from alerts.trading import models as m
from alerts.trading import schemas as s
from sqlalchemy import select
from test_trading_entry_modes import account_id as account_id
from test_trading_entry_modes import prepare_deferred, start_deferred
from test_trading_management import roundtrip
from test_trading_touch_execution import broker as broker
from test_trading_touch_execution import fill, spec, tick
from test_trading_trend_pending import rolling_spec


def start(database, aid, broker, body, count):
    with database.begin() as db:
        acct = service.account(db, aid)
        draft = prepare_deferred(db, acct, body)
        start_deferred(db, acct, draft)
    for _ in range(count):
        tick(database, aid)
        roundtrip(database, aid, broker)
    return draft["id"]


def cancel(database, aid, pid):
    with database.begin() as db:
        acct = service.account(db, aid)
        plan = db.get(m.Plan, pid)
        workflow_actions.change(
            db,
            acct,
            s.WorkflowControl(
                idempotency_key="withdraw-test",
                account_id=aid,
                plan_id=pid,
                version=1,
                approved_version=1,
                control_seq=workflow_actions.control(db, plan).sequence,
                control="cancel_entry",
            ),
        )


def reject(database, aid, broker, action):
    with database.begin() as db:
        acct = service.account(db, aid)
        frame = bridge.dispatch(db, acct, 1)
        assert frame["payload"]["action"] == action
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
    with database.begin() as db:
        acct = service.account(db, aid)
        bridge.sync(
            db,
            acct,
            1,
            s.Snapshot.model_validate(dict(broker.snapshot(), sequence=acct.sequence + 1)),
        )


def test_cancel_after_rejected_roll(database, account_id, broker, monkeypatch):
    monkeypatch.setattr(settings, "oms_trend_pending_accounts", frozenset({account_id}))
    monkeypatch.setattr(entry_signal, "bind", lambda *a, **kw: None)
    monkeypatch.setattr(managed_exit, "verify_plan_trends", lambda *a, **kw: None)
    monkeypatch.setattr(entry_signal, "verify_source", lambda *a: {"bid": "1.10000"})
    line = {"price": "1.10200"}
    monkeypatch.setattr(trend_pending, "projection", lambda *a: line.copy())
    body = spec(1)
    body["steps"][0]["condition"] = rolling_spec("sell_limit")["steps"][0]["condition"]
    pid = start(database, account_id, broker, body, 1)
    line["price"] = "1.10210"
    tick(database, account_id)
    reject(database, account_id, broker, "modify")
    tick(database, account_id)
    cancel(database, account_id, pid)
    tick(database, account_id)
    assert roundtrip(database, account_id, broker)[0]["payload"]["action"] == "cancel"
    tick(database, account_id)
    with database.begin() as db:
        assert db.get(m.Plan, pid).state == "expired"
        assert (
            workflow.read(db, service.account(db, account_id), pid)[0]["workflow"]["group"]
            == "ended"
        )


def test_cancel_refusal_does_not_block_sibling_or_blind_retry(database, account_id, broker):
    pid = start(database, account_id, broker, spec(2), 2)
    cancel(database, account_id, pid)
    tick(database, account_id)
    reject(database, account_id, broker, "cancel")
    tick(database, account_id)
    assert roundtrip(database, account_id, broker)[0]["payload"]["action"] == "cancel"
    for _ in range(3):
        tick(database, account_id)
    with database.begin() as db:
        assert len(list(db.scalars(select(m.Command)))) == 4
        w = workflow.read(db, service.account(db, account_id), pid)[0]["workflow"]
        assert w["group"] == "processing" and not w["entry_cancelled"]
    cancel(database, account_id, pid)
    tick(database, account_id)
    assert roundtrip(database, account_id, broker)[0]["payload"]["action"] == "cancel"
    tick(database, account_id)
    assert not broker.snapshot()["orders"]


@pytest.mark.parametrize("case", ["over", "unconfirmed", "filled", "other_unknown"])
def test_existing_risk(database, account_id, broker, case):
    pid = start(database, account_id, broker, spec(2), 2)
    if case == "filled":
        fill(database, account_id, broker, 0)
    with database.begin() as db:
        acct = service.account(db, account_id)
        snap = broker.snapshot()
        if case == "other_unknown":
            snap["orders"].pop(0)
        elif case == "unconfirmed":
            snap["instruments"] = []
        else:
            snap["instruments"][0]["tick_value"] = "3"
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(dict(snap, sequence=acct.sequence + 1)))
    if case == "other_unknown":
        cancel(database, account_id, pid)
    tick(database, account_id)
    with database.begin() as db:
        acct = service.account(db, account_id)
        cmds = list(db.scalars(select(m.Command).where(m.Command.state == "accepted")))
        if case == "unconfirmed":
            assert not cmds
            return
        assert len(cmds) == 1 and cmds[0].payload["action"] == "cancel"
        assert bridge.dispatch(db, acct, 1)
        assert db.get(m.Plan, pid).state == "active"


def test_cleanup_superseded_by_manual_cancel(database, account_id, broker):
    pid = start(database, account_id, broker, spec(3), 1)
    tick(database, account_id)
    reject(database, account_id, broker, "open")
    tick(database, account_id)
    cancel(database, account_id, pid)
    assert roundtrip(database, account_id, broker)[0]["payload"]["action"] == "cancel"
    tick(database, account_id)
    with database.begin() as db:
        assert db.get(m.Plan, pid).state == "expired"
        assert len(list(db.scalars(select(m.Command)))) == 3


def test_risk_withdrawal_is_durable(database, account_id, broker):
    pid = start(database, account_id, broker, spec(2), 2)
    with database.begin() as db:
        acct = service.account(db, account_id)
        snap = broker.snapshot()
        snap["instruments"][0]["tick_value"] = "3"
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(dict(snap, sequence=acct.sequence + 1)))
    for _ in range(2):
        tick(database, account_id)
        assert roundtrip(database, account_id, broker)[0]["payload"]["action"] == "cancel"
    for _ in range(2):
        tick(database, account_id)
    with database.begin() as db:
        acct = service.account(db, account_id)
        assert not bridge.dispatch(db, acct, 1)
        assert len(list(db.scalars(select(m.Command)))) == 4
        info = db.get(m.ConditionState, (pid, 1, "entry")).evidence
        assert info["touch"]["breach"]["reason"] == "RISK_LIMIT"
        assert workflow.read(db, acct, pid)[0]["workflow"]["group"] == "processing"
