"""Real terminal remainder records plus conserved broker quantities are required."""

import json
import os
import time
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

import pytest

from adapters.mt4.agent.files import atomic
from adapters.mt4.agent.journal import Journal, digest
from adapters.mt4.agent.reconcile import main, proposal


@pytest.fixture
def case(tmp_path):
    root = tmp_path / "MQL4" / "Files" / "MWBridge"
    root.mkdir(parents=True)
    logs = tmp_path / "logs"
    logs.mkdir()
    identity = {"broker": "test-broker", "server": "test-demo", "login": "123456",
                "environment": "demo", "currency": "CHF", "terminal_id": "isolated-test"}
    original = {"ticket": "1001", "symbol": "EURUSD", "order_type": "buy", "lots": "0.0200000000",
                "open_price": "1.1000000000", "sl": "1.0900000000", "tp": "1.1200000000", "status": "position"}
    remaining = {**original, "ticket": "1002", "lots": "0.0100000000", "broker_time": "native"}
    closed = {**original, "lots": "0.0100000000", "status": "closed", "broker_time": "native"}
    at = int(time.time() * 1000)
    key = str(uuid4())
    payload = {"action": "close", "symbol": "EURUSD", "ticket": "1001", "lots": "0.01",
               "expected_order_hash": digest(original)}
    frame = {"command_id": key, "intent_hash": digest(payload), "identity": identity,
             "payload": payload, "expires_at": at + 20000}
    journal_path = tmp_path / "journal.sqlite"
    journal = Journal(journal_path)
    journal.receive(frame)
    unknown = {"command_id": key, "state": "unknown", "evidence": {"intent_hash": frame["intent_hash"]}}
    journal.save_result(key, unknown)
    journal.close()
    atomic(root / (key + ".executing"), frame["intent_hash"])
    atomic(root / (key + ".result.json"), json.dumps(unknown))
    snapshot = {"identity": identity, "captured_at": at, "complete": True, "ea_online": True,
                "broker_online": True, "orders": [remaining], "history": [closed]}
    atomic(root / "snapshot.json", json.dumps(snapshot))
    os.utime(root / "snapshot.json", (at / 1000, at / 1000))
    moment = datetime.fromtimestamp(at / 1000)
    log = logs / (moment.strftime("%Y%m%d") + ".log")
    line = "0\t" + moment.strftime("%H:%M:%S.%f")[:-3] + (
        "\t'123456': remainder of order #1001 was opened : #1002 buy 0.01 EURUSD "
        "at 1.10000 sl: 1.09000 tp: 1.12000")
    log.write_text(line + "\n", encoding="utf-16")
    config = {"identity": identity, "terminal_files": str(root), "journal_path": str(journal_path)}
    return {"config": config, "installation": tmp_path, "command_id": key, "at": at,
            "root": root, "snapshot": snapshot, "log": log, "line": line}


def test_explicit_relation_and_original_quantity_hash_allow_readonly_proposal(case):
    before = {p.name: p.read_bytes() for p in case["root"].iterdir()}
    receipt, _, _ = proposal(case["config"], case["installation"], case["command_id"], at=case["at"])
    assert receipt["state"] == "succeeded"
    assert receipt["evidence"]["remaining_ticket"] == "1002"
    assert receipt["evidence"]["closed_lots"] == "0.01"
    assert receipt["evidence"]["remaining_order"]["lots"] == "0.0100000000"
    assert {p.name: p.read_bytes() for p in case["root"].iterdir()} == before
    assert "123456" not in json.dumps(receipt)


@pytest.mark.parametrize("change", ["no_relation", "duplicate_relation", "wrong_account", "changed_protection",
                                    "wrong_closed_quantity", "missing_history", "stale", "live"])
def test_unproven_relation_stays_unknown(case, change):
    config = deepcopy(case["config"])
    snap = case["snapshot"]
    if change == "no_relation":
        case["log"].write_text("similar looking order #1002\n", encoding="utf-16")
    elif change == "duplicate_relation":
        case["log"].write_text((case["line"] + "\n") * 2, encoding="utf-16")
    elif change == "wrong_account":
        case["log"].write_text(case["line"].replace("'123456'", "'999999'"), encoding="utf-16")
    elif change == "changed_protection":
        snap["orders"][0]["sl"] = "1.0800000000"
    elif change == "wrong_closed_quantity":
        snap["history"][0]["lots"] = "0.0200000000"
    elif change == "missing_history":
        snap["history"] = []
    elif change == "stale":
        snap["captured_at"] -= 15001
    elif change == "live":
        config["identity"]["environment"] = "live"
    atomic(case["root"] / "snapshot.json", json.dumps(snap))
    os.utime(case["root"] / "snapshot.json", (case["at"] / 1000, case["at"] / 1000))
    with pytest.raises(ValueError):
        proposal(config, case["installation"], case["command_id"], at=case["at"])
    result = json.loads((case["root"] / (case["command_id"] + ".result.json")).read_text())
    assert result["state"] == "unknown"


def test_apply_preserves_unknown_and_updates_only_same_uuid_result(case, monkeypatch):
    config_path = case["installation"] / "config.json"
    config_path.write_text(json.dumps(case["config"]))
    target = case["root"] / (case["command_id"] + ".result.json")
    before = target.read_text()
    monkeypatch.setattr("sys.argv", ["reconcile", "--config", str(config_path), "--installation-root",
                                    str(case["installation"]), "--command-id", case["command_id"], "--apply"])
    main()
    assert json.loads(target.read_text())["state"] == "succeeded"
    assert target.with_suffix(target.suffix + ".before-reconcile").read_text() == before
    # The running agent owns the writer; this tool did not alter its SQLite facts.
    journal = Journal(case["config"]["journal_path"])
    assert journal.result(case["command_id"])["state"] == "unknown"
    journal.close()


def test_ansi_terminal_log_accepts_only_structured_ascii_relation(case):
    case["log"].write_bytes(("0\t00:00:00.000\t终端启动\n" + case["line"] + "\n").encode("cp936"))
    receipt, _, _ = proposal(case["config"], case["installation"], case["command_id"], at=case["at"])
    assert receipt["state"] == "succeeded"


@pytest.mark.parametrize("backup_state", ["absent", "same", "different"])
@pytest.mark.parametrize("explicit_record", [True, False])
def test_agent_queries_reconcile_only_explicit_broker_relationship(case, monkeypatch, explicit_record, backup_state):
    from adapters.mt4.agent import agent

    if not explicit_record:
        case["log"].write_text("no explicit broker relation\n", encoding="utf-16")
    target = case["root"] / (case["command_id"] + ".result.json")
    if backup_state != "absent":
        target.with_suffix(target.suffix + ".before-reconcile").write_text(
            target.read_text() if backup_state == "same" else "different unknown", encoding="utf-8")
    sent, resources = [], []

    class Done(BaseException):
        pass

    class Socket:
        def __enter__(self):
            self.frames = iter([{"protocol": "mw-mt4-v1", "generation": 2},
                {"type": "query_results", "command_ids": [case["command_id"]]}])
            return self

        def __exit__(self, *args):
            pass

        def recv(self, **kwargs):
            try:
                return json.dumps(next(self.frames))
            except StopIteration:
                raise Done() from None

        def send(self, value):
            sent.append(json.loads(value))

    terminal_factory, journal_factory = agent.FileTerminal, agent.Journal

    def terminal(*args):
        item = terminal_factory(*args)
        resources.append(item.lock)
        return item

    def journal(*args):
        item = journal_factory(*args)
        resources.append(item.db)
        return item

    monkeypatch.setattr(agent, "connect", lambda *args, **kwargs: Socket())
    monkeypatch.setattr(agent, "FileTerminal", terminal)
    monkeypatch.setattr(agent, "Journal", journal)
    try:
        with pytest.raises(Done):
            agent.run({**case["config"], "url": "wss://example.test/api/trading/bridge/demo", "token": "fixture"})
        receipt = next(m["body"] for m in sent if m["type"] == "receipt")
        assert receipt["state"] == ("succeeded" if explicit_record and backup_state != "different" else "unknown")
        assert not (case["root"] / "command.tsv").exists()
        assert resources[-1].execute("SELECT count(*) FROM commands").fetchone()[0] == 1
        saved = json.loads(resources[-1].execute("SELECT result FROM commands").fetchone()[0])
        assert saved == receipt
    finally:
        for resource in resources:
            resource.close()
