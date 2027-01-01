"""Real file/journal agent loop across EA outage and the backend busy fence."""

import json
import os
import time

import pytest
from test_trading_commands import snapshot
from websockets.datastructures import Headers
from websockets.exceptions import InvalidMessage, InvalidStatus
from websockets.http11 import Response

from adapters.mt4.agent import agent


@pytest.mark.parametrize("handshake_error", [InvalidStatus(Response(403, "Forbidden", Headers())),
                                           InvalidMessage("did not receive a valid HTTP response")])
def test_agent_recovers_stale_ea_then_busy_bridge_without_replaying(tmp_path, monkeypatch, handshake_error):
    snap = snapshot().model_dump()
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snap))
    os.utime(path, (time.time() - 60, time.time() - 60))
    sent, attempts, waits, resources = [], [], [], []
    tls_context = object()

    class Done(BaseException):
        pass

    class Socket:
        def __enter__(self):
            self.hello = True
            return self

        def __exit__(self, *args):
            pass

        def recv(self, **kwargs):
            if self.hello:
                self.hello = False
                return json.dumps({"protocol": "mw-mt4-v1", "generation": len(attempts)})
            raise Done()

        def send(self, value):
            sent.append(json.loads(value))

    def connect(*args, **kwargs):
        attempts.append(1)
        assert kwargs["ssl"] is tls_context
        if len(attempts) == 2:
            raise handshake_error
        return Socket()

    def sleep(seconds):
        waits.append(seconds)
        path.touch()

    terminal_factory, journal_factory = agent.FileTerminal, agent.Journal

    def terminal(*args):
        result = terminal_factory(*args)
        resources.append(result.lock)
        return result

    def journal(*args):
        result = journal_factory(*args)
        resources.append(result.db)
        return result

    monkeypatch.setattr(agent, "connect", connect)
    monkeypatch.setattr(agent.ssl, "create_default_context", lambda cafile=None: tls_context)
    monkeypatch.setattr(agent.time, "sleep", sleep)
    monkeypatch.setattr(agent, "FileTerminal", terminal)
    monkeypatch.setattr(agent, "Journal", journal)
    try:
        with pytest.raises(Done):
            agent.run({"url": "wss://example.test/api/trading/bridge/demo", "token": "test-only",
                       "identity": snap["identity"], "terminal_files": str(tmp_path),
                       "journal_path": str(tmp_path / "journal.sqlite"),
                       "ca_file": str(tmp_path / "lan-ca.pem")})
        assert len(attempts) == 3
        assert waits == [5, 5]
        assert [m["type"] for m in sent] == ["snapshot"]
        assert resources[-1].execute("SELECT count(*) FROM commands").fetchone()[0] == 0
        assert not (tmp_path / "command.tsv").exists()
    finally:
        for resource in resources:
            resource.close()


def test_result_query_persists_corrected_receipt_without_handoff(tmp_path, monkeypatch):
    from adapters.mt4.agent.journal import Journal, digest

    snap = snapshot().model_dump()
    (tmp_path / "snapshot.json").write_text(json.dumps(snap))
    key = "00000000-0000-4000-8000-000000000001"
    frame = {"command_id": key, "intent_hash": digest({}), "payload": {}}
    path = tmp_path / "journal.sqlite"
    journal = Journal(path)
    journal.receive(frame)
    journal.save_result(key, {"command_id": key, "state": "unknown", "evidence": {}})
    journal.close()
    final = {"command_id": key, "state": "succeeded", "evidence": {"broker_verified": True}}
    (tmp_path / (key + ".result.json")).write_text(json.dumps(final))
    sent, resources = [], []

    class Done(BaseException):
        pass

    class Socket:
        def __enter__(self):
            self.frames = iter([{"protocol": "mw-mt4-v1", "generation": 2},
                                {"type": "query_results", "command_ids": [key]}])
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

    terminal_factory = agent.FileTerminal
    journal_factory = agent.Journal

    def terminal(*args):
        result = terminal_factory(*args)
        resources.append(result.lock)
        return result

    def make_journal(*args):
        result = journal_factory(*args)
        resources.append(result.db)
        return result

    monkeypatch.setattr(agent, "connect", lambda *args, **kwargs: Socket())
    monkeypatch.setattr(agent, "FileTerminal", terminal)
    monkeypatch.setattr(agent, "Journal", make_journal)
    try:
        with pytest.raises(Done):
            agent.run({"url": "wss://example.test/api/trading/bridge/demo", "token": "test-only",
                       "identity": snap["identity"], "terminal_files": str(tmp_path), "journal_path": str(path)})
        assert [m for m in sent if m["type"] == "receipt"] == [{"type": "receipt", "body": final}]
        assert not (tmp_path / "command.tsv").exists()
        assert json.loads(resources[-1].execute("SELECT result FROM commands WHERE id=?", (key,)).fetchone()[0]) == final
    finally:
        for resource in resources:
            resource.close()


@pytest.mark.parametrize("code", [5, 32, 33, 112, None])
def test_terminal_poll_retries_only_transient_windows_locks(monkeypatch, code):
    calls, waits = [], []
    monkeypatch.setattr(agent.time, "sleep", waits.append)

    class Terminal:
        def lease(self, generation):
            calls.append(generation)
            if len(calls) < 3:
                error = OSError("transient")
                error.winerror = code
                raise error

        def snapshot(self):
            return {"sequence": 7}

    if code in (5, 32, 33):
        assert agent.poll_terminal(Terminal(), 4) == {"sequence": 7}
        assert calls == [4] * 3
        assert waits == [0.025, 0.05]
    else:
        with pytest.raises(OSError):
            agent.poll_terminal(Terminal(), 4)
        assert calls == [4] and not waits


@pytest.mark.parametrize("code", [32, None])
def test_snapshot_lock_exhaustion_is_bounded(monkeypatch, code):
    waits = []
    monkeypatch.setattr(agent.time, "sleep", waits.append)

    class Terminal:
        reads = 0

        def lease(self, generation):
            assert generation == 7

        def snapshot(self):
            self.reads += 1
            error = PermissionError("snapshot in use")
            error.winerror = code
            raise error

    terminal = Terminal()
    with pytest.raises(PermissionError):
        agent.poll_terminal(terminal, 7)
    assert terminal.reads == 4
    assert sum(waits) == pytest.approx(0.15)
