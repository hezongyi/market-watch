"""Synthetic broker round trips, original shares, restart and manual conflicts."""

from copy import deepcopy

import pytest
from alerts.storage import now_ms
from alerts.trading import bridge, management, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.conditions import atr_threshold, crossing, freeze_observed_root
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
