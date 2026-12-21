"""One approved plan across persistent backend, executor and broker restarts.

Synthetic only: no socket, external database or terminal is used by this test.
"""

import json
import os
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from alerts import storage
from alerts.trading import bridge, management, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from test_trading_commands import intent, snapshot

from adapters.mt4.agent import mock
from adapters.mt4.agent.journal import Journal, canonical
from adapters.mt4.agent.mock import MockTerminal


@pytest.mark.parametrize("currency", ["USD", "CHF"])
@pytest.mark.parametrize("preserve_ticket", [False, True])
def test_approved_plan_lifecycle_with_lost_receipt_and_restart(tmp_path, monkeypatch, currency, preserve_ticket):
    snap = snapshot().model_dump()
    # Start the simulated clock at the snapshot, so a real millisecond boundary
    # cannot make the initial broker facts appear to come from the future.
    clock = [snap["captured_at"]]
    for module in (bridge, management, service):
        monkeypatch.setattr(module, "now_ms", lambda: clock[0])
    monkeypatch.setattr(mock, "time", SimpleNamespace(time=lambda: clock[0] / 1000))
    snap["identity"]["currency"] = currency
    if currency == "CHF":
        snap["instruments"][0]["tick_value"] = "0.8"
        snap["usd_chf_quote"] = dict(bid="0.8", ask="0.81", observed_at=clock[0], broker_time="fixture")
    engine = create_engine("sqlite:///" + str(tmp_path / "backend.sqlite"))
    storage.bootstrap(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    from conftest import trading_heartbeats
    trading_heartbeats(factory)
    terminal = MockTerminal(tmp_path / "broker.sqlite", snap, preserve_ticket=preserve_ticket)
    journal = Journal(tmp_path / "agent.sqlite")
    trace = []
    generation = 1
    expiry = clock[0] + 120_000
    common = {k: v for k, v in intent().items() if k in
              {"symbol", "rule_version", "max_spread", "max_deviation", "max_loss_usd"}}
    protect = dict(common, action="modify", position_step="entry", sl_policy="entry_break_even_v1")
    close = dict(common, action="close", position_step="entry", original_fraction="0.5")
    def condition(value):
        return dict(kind="cross_above", source="mt4_r_v1", threshold=value)
    try:
        with factory.begin() as db:
            acct = m.Account(identity=snap["identity"], token_hash=bridge.digest_token("fixture"), enabled=True,
                             snapshot=snap, observed_at=clock[0], sequence=1, generation=generation)
            db.add(acct)
            db.flush()
            aid = acct.id
            # This v1 revision predates single-entry admission. Restore that policy only for seeding.
            from alerts.trading import entry_preparation
            with monkeypatch.context() as legacy:
                legacy.setattr(entry_preparation, "require_single_entry", lambda spec: None)
                p = service.save_plan(db, acct, s.SavePlan(account_id=aid, expected_version=0, idempotency_key="save",
                    spec=dict(title="Synthetic full lifecycle", expires_at=expiry, max_account_risk_usd="400", steps=[
                        dict(id="entry", condition=dict(kind="cross_above", threshold="1.10005"), intent=intent()),
                        dict(id="protect", after="entry", condition=condition("1"), intent=protect),
                        dict(id="half", after="protect", condition=condition("1.5"), intent=close),
                        dict(id="rest", after="half", condition=condition("2"), intent=close),
                        dict(id="pending", after="rest", intent=intent(order_type="buy_limit", price="1.09900")),
                        dict(id="expiry", after="pending", condition=dict(kind="expiry"),
                             intent=dict(common, action="cancel", position_step="pending")),
                    ])))
                service.approve_plan(db, acct, s.ApprovePlan(account_id=aid, plan_id=p["id"], version=1,
                    digest=p["digest"], idempotency_key="approve"))
            service.control_plan(db, acct, s.ControlPlan(account_id=aid, plan_id=p["id"], version=1,
                control="activate", idempotency_key="activate"))
        trace.append("one immutable plan approved and activated")

        def sync(bid=None):
            clock[0] += 1
            current = terminal.snapshot()
            if bid:
                current["quotes"]["EURUSD"].update(bid=bid, ask=str(Decimal(bid) + Decimal("0.00010")))
                # Persist an explicitly simulated broker tick, so later receipts
                # and restart snapshots retain the same executable quote.
                with terminal.db:
                    terminal.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(current),))
            with factory.begin() as db:
                acct = service.account(db, aid)
                current["sequence"] = acct.sequence + 1
                bridge.sync(db, acct, generation, s.Snapshot.model_validate(current))

        def evaluate():
            with factory.begin() as db:
                management.tick(db, service.account(db, aid))

        def execute(step, *, lose_receipt=False):
            evaluate()
            with factory.begin() as db:
                frame = bridge.dispatch(db, service.account(db, aid), generation)
                assert frame and db.get(m.Command, frame["command_id"]).step_id == step
            assert journal.receive(frame)
            receipt = terminal.execute(frame)
            if not lose_receipt:
                journal.save_result(frame["command_id"], receipt)
                with factory.begin() as db:
                    bridge.receipt(db, service.account(db, aid), generation, s.Receipt.model_validate(receipt))
                sync()
            trace.append(step + (": broker committed; receipt lost" if lose_receipt else ": confirmed"))
            return frame

        sync("1.10000")
        evaluate()  # Baseline below entry threshold.
        sync("1.10010")
        frame = execute("entry", lose_receipt=True)
        # Close every persistent connection and reconstruct them from disk.
        terminal.close()
        journal.close()
        engine.dispose()
        engine = create_engine("sqlite:///" + str(tmp_path / "backend.sqlite"))
        factory = sessionmaker(engine, expire_on_commit=False)
        terminal = MockTerminal(tmp_path / "broker.sqlite", snap, preserve_ticket=preserve_ticket)
        journal = Journal(tmp_path / "agent.sqlite")
        clock[0] += 21_000
        with factory.begin() as db:
            acct = service.account(db, aid)
            generation = bridge.connect(db, acct, "fixture")
            assert db.get(m.Command, frame["command_id"]).state == "unknown"
            assert bridge.dispatch(db, acct, generation) is None
        assert not journal.receive(frame)
        assert terminal.db.execute("SELECT count(*) FROM facts WHERE key!='snapshot'").fetchone()[0] == 1
        sync()
        evaluate()  # Unknown freezes background actions too.
        with factory() as db:
            assert db.scalar(select(func.count()).select_from(m.Command)) == 1
        recovered = terminal.query(frame["command_id"])
        assert recovered and recovered["evidence"]["journal_recovered"]
        journal.save_result(frame["command_id"], recovered)
        with factory.begin() as db:
            bridge.receipt(db, service.account(db, aid), generation, s.Receipt.model_validate(recovered))
        trace.append("backend/agent/broker restarted; unknown frozen; durable query recovered without execute")
        sync("1.10900")
        evaluate()
        sync("1.11100")
        execute("protect")
        assert terminal.snapshot()["orders"][0]["sl"] == "1.10010"
        sync("1.11400")
        evaluate()
        sync("1.11600")
        execute("half")
        assert Decimal(terminal.snapshot()["orders"][0]["lots"]) == Decimal("0.05")
        sync("1.11900")
        evaluate()
        sync("1.12100")
        execute("rest")
        assert terminal.snapshot()["orders"] == []
        execute("pending")
        assert terminal.snapshot()["orders"][0]["status"] == "pending"
        clock[0] = expiry + 1
        sync()
        execute("expiry")
        evaluate()
        with factory.begin() as db:
            acct = service.account(db, aid)
            assert db.get(m.Plan, p["id"]).state == "expired"
            result = service.control_plan(db, acct, s.ControlPlan(account_id=aid, plan_id=p["id"], version=1,
                control="archive", idempotency_key="archive"))
            assert result["state"] == "archived"
            commands = list(db.scalars(select(m.Command)))
            assert len(commands) == 6 and all(c.state == "succeeded" for c in commands)
            assert [c.payload["lots"] for c in commands if c.payload["action"] == "close"] == ["0.05", "0.05"]
            assert db.scalar(select(func.count()).select_from(m.Revision)) == 1
        trace.append("expiry cancelled pending; positive close/cancel evidence archived the plan")
        assert not terminal.snapshot()["orders"]
        assert terminal.db.execute("SELECT count(*) FROM facts WHERE key!='snapshot'").fetchone()[0] == 6
        output = os.environ.get("TRADING_SCENARIO_OUTPUT")
        if output:
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            (directory / f"lifecycle-{currency}-{'same' if preserve_ticket else 'new'}-ticket.json").write_text(
                json.dumps(dict(synthetic=True, currency=currency, preserve_ticket=preserve_ticket,
                                trace=trace, commands=6, final_orders=0, state="archived"), indent=2) + "\n")
    finally:
        terminal.close()
        journal.close()
        engine.dispose()
