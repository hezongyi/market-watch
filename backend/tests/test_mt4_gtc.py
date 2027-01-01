"""GTC file handoff, journal replay and broker evidence without a real terminal."""

import json
import time
from pathlib import Path
from uuid import uuid4

import pytest
from alerts.trading.domain import order_hash
from alerts.trading.reconciliation import pending_fill_matches
from alerts.trading.schemas import Action, Order, Snapshot
from test_trading_commands import snapshot as base_snapshot

from adapters.mt4.agent.files import FileTerminal, PreconditionChanged
from adapters.mt4.agent.journal import Journal, digest
from adapters.mt4.agent.mock import MockTerminal


@pytest.fixture
def terminal(tmp_path):
    snapshot = base_snapshot().model_dump(mode="json")
    snapshot.update(pending_gtc_v1=True, pending_modify_expiry_v1=True, ea_build="1.116")
    # Capability evidence belongs to each writer, independently of prior sessions.
    snapshot.pop("file_pending_gtc_v1", None)
    identity = snapshot["identity"]
    (tmp_path / "snapshot.json").write_text(json.dumps(snapshot))
    instance = FileTerminal(tmp_path, identity)
    try:
        yield instance
    finally:
        instance.lock.close()


def frame(terminal, **updates):
    payload = dict(
        action="open",
        symbol="EURUSD",
        order_type="buy_stop",
        price="1.11",
        sl="1.10",
        lots="0.01",
        max_spread="0.0003",
        max_deviation="0.0001",
        rule_version="rule",
        max_loss_usd="15",
        gtc=True,
    )
    payload.update(updates)
    payload = {k: v for k, v in payload.items() if v is not None}
    return dict(
        command_id=str(uuid4()),
        identity=terminal.identity,
        generation=2,
        payload=payload,
        intent_hash=digest(payload),
        max_account_risk_usd="50",
        expires_at=int(time.time() * 1000) + 15000,
    )


def mailbox(terminal):
    return (terminal.root / "command.tsv").read_text().rstrip("\n").split("\t")


def pending(terminal, **changes):
    snap = terminal.snapshot()
    order = dict(
        status="pending",
        order_type="buy_stop",
        ticket="134",
        symbol="EURUSD",
        lots="0.01",
        open_price="1.11",
        sl="1.10",
        tp="0",
        gtc=True,
        open_time="2026.12.31 11:00:00",
    )
    order.update(changes)
    snap["orders"] = [order]
    (terminal.root / "snapshot.json").write_text(json.dumps(snap))
    return frame(
        terminal,
        action="modify",
        ticket=order["ticket"],
        expected_order_hash=order_hash(order),
        order_type=None,
        lots=None,
        sl=None,
        price="1.12",
    )


@pytest.mark.parametrize("kind", ["buy_stop", "sell_stop", "buy_limit", "sell_limit"])
def test_gtc_open_and_journal_restart(terminal, kind):
    snap = terminal.snapshot()
    current = Snapshot.model_validate(snap)
    assert current.pending_gtc_v1 and current.file_pending_gtc_v1
    assert current.ea_build == "1.116" and current.agent_build == "rolling-3"
    cmd = frame(terminal, order_type=kind, sl="1.10" if kind.startswith("buy") else "1.12")
    assert Action.model_validate(cmd["payload"]).model_dump(exclude_unset=True) == cmd["payload"]
    journal_file = terminal.root / "journal.sqlite"
    journal = Journal(journal_file)
    try:
        assert journal.receive(cmd)
        assert terminal.execute(cmd) is None
    finally:
        journal.close()
    fields = mailbox(terminal)
    assert fields[0] == "mw-mt4-v1-gtc"
    assert fields[4] == str(cmd["expires_at"] // 1000)
    assert fields[11] == kind and fields[27:] == ["-", kind, "0", "GTC"]
    # Activation before the first read returns a position, never a fabricated GTC ticket.
    order = dict(
        ticket="134",
        symbol="EURUSD",
        order_type=kind.split("_")[0],
        status="position",
        lots=cmd["payload"]["lots"],
        open_price=cmd["payload"]["price"],
        sl=cmd["payload"]["sl"],
        tp="0",
        broker_time="2026.12.31 11:00:00",
        comment="MW:" + cmd["command_id"][:20],
    )
    receipt = dict(
        command_id=cmd["command_id"],
        state="succeeded",
        evidence=dict(broker_verified=True, intent_hash=cmd["intent_hash"], order=order),
    )
    (terminal.root / (cmd["command_id"] + ".result.json")).write_text(json.dumps(receipt))
    journal = Journal(journal_file)
    try:
        assert not journal.receive(cmd)
        result = terminal.query(cmd["command_id"])
        fill = Order.model_validate(result["evidence"]["order"])
        assert fill.gtc is None and fill.status == "position"
        assert pending_fill_matches(fill.model_dump(), cmd["command_id"])
        journal.save_result(cmd["command_id"], result)
        assert journal.result(cmd["command_id"]) == receipt
        assert mailbox(terminal) == fields
    finally:
        journal.close()


def test_gtc_modify_and_legacy_handoffs(terminal):
    modify = pending(terminal)
    assert Action.model_validate(modify["payload"]).gtc is True
    terminal.execute(modify)
    assert mailbox(terminal)[27:] == ["2026.12.31 11:00:00", "buy_stop", "0", "GTC"]
    expiry = 1800000000000
    cmd = pending(terminal, gtc=None, expiration=expiry)
    cmd["payload"].pop("gtc")
    cmd["payload"]["expected_expiration"] = expiry
    cmd["intent_hash"] = digest(cmd["payload"])
    terminal.execute(cmd)
    assert mailbox(terminal)[27:] == ["2026.12.31 11:00:00", "buy_stop", str(expiry)]
    terminal.execute(frame(terminal, gtc=None, pending_until=expiry))
    assert mailbox(terminal)[27:] == [str(expiry // 1000)]
    terminal.execute(frame(terminal, gtc=None, order_type="buy"))
    assert len(mailbox(terminal)) == 27 and mailbox(terminal)[0] == "mw-mt4-v1"


@pytest.mark.parametrize(
    "change",
    [
        {"order_type": "buy"},
        {"order_type": "sell"},
        {"order_type": None},
        {"action": "close"},
        {"gtc": "true"},
        {"gtc": 1},
        {"pending_until": 1800000000000},
        {"expected_expiration": 1800000000000},
    ],
)
def test_gtc_never_falls_back(terminal, change):
    with pytest.raises(PreconditionChanged):
        terminal.execute(frame(terminal, **change))
    assert not (terminal.root / "command.tsv").exists()


@pytest.mark.parametrize(
    "change",
    [
        {"gtc": None},
        {"gtc": False},
        {"expiration": 1800000000000},
        {"status": "position", "order_type": "buy"},
        {"order_type": "sell"},
    ],
)
def test_gtc_modify_needs_live_evidence(terminal, change):
    with pytest.raises(PreconditionChanged):
        terminal.execute(pending(terminal, **change))
    assert not (terminal.root / "command.tsv").exists()


def test_gtc_guards_old_terminal_and_stop_edit(terminal):
    cmd = pending(terminal)
    cmd["payload"]["sl"] = "1.08"
    with pytest.raises(PreconditionChanged):
        terminal.execute(cmd)
    cmd = frame(terminal)
    with pytest.raises(PreconditionChanged):
        terminal.execute(dict(cmd, opening_guard={"branch": "market"}))
    snap = terminal.snapshot()
    del snap["pending_gtc_v1"]
    (terminal.root / "snapshot.json").write_text(json.dumps(snap))
    with pytest.raises(PreconditionChanged):
        terminal.execute(cmd)
    assert not (terminal.root / "command.tsv").exists()


def test_gtc_mock_preserves_order_and_receipt(terminal):
    broker = MockTerminal(terminal.root / "mock.sqlite", terminal.snapshot())
    try:
        cmd = frame(terminal)
        result = broker.execute(cmd)
        assert result == broker.execute(cmd)
        order = result["evidence"]["order"]
        assert Order.model_validate(order).gtc is True and "expiration" not in order
        assert Snapshot.model_validate(broker.snapshot()).orders[0].gtc is True
        edit = frame(
            terminal,
            action="modify",
            ticket=order["ticket"],
            expected_order_hash=order_hash(order),
            order_type=None,
            lots=None,
            sl=None,
            price="1.12",
        )
        changed = broker.execute(edit)["evidence"]["order"]
        assert changed == dict(order, open_price="1.12")
        assert broker.snapshot()["orders"] == [changed]
        cancel = frame(
            terminal,
            action="cancel",
            ticket=order["ticket"],
            expected_order_hash=order_hash(changed),
            order_type=None,
            gtc=None,
            lots=None,
            sl=None,
            price=None,
        )
        receipt = broker.execute(cancel)
        cancelled = Order.model_validate(receipt["evidence"]["order"])
        assert cancelled.status == "cancelled" and cancelled.gtc is None
        assert Snapshot.model_validate(broker.snapshot()).orders == []
    finally:
        broker.close()


def test_ea_gtc_protocol_guards_surround_only_broker_call():
    ea = (Path(__file__).resolve().parents[2] / "adapters/mt4/ea/MW_DWX_Server_MT4.mq4").read_text()
    before, after = ea.split("ticket=OrderSend(")
    assert 'gtc?FileProtocol()+"-gtc"' in before and "gtc=fields==31" in before
    assert "requestedType<OP_BUYLIMIT" in before and "type!=requestedType" in before
    assert "gtc && expiry!=0" in before and "gtc && (OrderExpiration()!=0" in before
    assert 'status=="pending" && OrderExpiration()==0' in before
    assert before.rindex("!GtcPriceReady(") > before.index('Atomic(id+".executing"')
    assert "OrderModify(ticket,price,sl,tp,expiry)" in after
    assert "gtc && OrderType()>=OP_BUYLIMIT && OrderExpiration()!=0" in after
    assert 'StringSubstr(OrderComment(),0,23)=="MW:"+StringSubstr(id,0,20)' in after


def test_duplicate_gtc_refusal_keeps_its_durable_evidence(terminal, monkeypatch):
    from contextlib import nullcontext

    from adapters.mt4.agent import agent

    # Old EA at first handoff. A reconnect with a capable EA must not retry this UUID.
    snap = terminal.snapshot()
    del snap["pending_gtc_v1"]
    path = terminal.root / "snapshot.json"
    path.write_text(json.dumps(snap))
    command = dict(frame(terminal), type="command")
    responses = []
    messages = iter(
        [
            {"protocol": "mw-mt4-v1", "generation": 2},
            command,
            command,
            {"type": "query_results", "command_ids": [command["command_id"]]},
        ]
    )

    class Socket:
        def recv(self, **kwargs):
            return json.dumps(next(messages))

        def send(self, value):
            message = json.loads(value)
            if message["type"] == "receipt":
                responses.append(message["body"])
                path.write_text(json.dumps(dict(snap, pending_gtc_v1=True)))

    journal = Journal(terminal.root / "journal.sqlite")
    monkeypatch.setattr(agent, "FileTerminal", lambda *args: terminal)
    monkeypatch.setattr(agent, "Journal", lambda *args: journal)
    monkeypatch.setattr(agent, "connect", lambda *args, **kwargs: nullcontext(Socket()))
    try:
        with pytest.raises(StopIteration):
            agent.run(
                dict(
                    url="wss://example.test/bridge",
                    token="fixture",
                    identity=terminal.identity,
                    terminal_files=str(terminal.root),
                    journal_path="test",
                )
            )
        assert len(responses) == 3
        assert responses[0]["state"] == "rejected" and responses[0]["evidence"]["not_submitted"]
        assert responses == [responses[0]] * 3
        assert not (terminal.root / "command.tsv").exists()
    finally:
        journal.close()
