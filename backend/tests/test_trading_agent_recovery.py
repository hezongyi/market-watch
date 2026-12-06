"""Real file/journal agent loop across EA outage and the backend busy fence."""

import json
import os
import time

import pytest
from test_trading_commands import snapshot
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from adapters.mt4.agent import agent


def test_agent_recovers_stale_ea_then_busy_bridge_without_replaying(tmp_path, monkeypatch):
    snap = snapshot().model_dump()
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snap))
    os.utime(path, (time.time() - 60, time.time() - 60))
    sent, attempts, waits, resources = [], [], [], []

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
        if len(attempts) == 2:
            raise InvalidStatus(Response(403, "Forbidden", Headers()))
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
    monkeypatch.setattr(agent.time, "sleep", sleep)
    monkeypatch.setattr(agent, "FileTerminal", terminal)
    monkeypatch.setattr(agent, "Journal", journal)
    try:
        with pytest.raises(Done):
            agent.run({"url": "wss://example.test/api/trading/bridge/demo", "token": "test-only",
                       "identity": snap["identity"], "terminal_files": str(tmp_path),
                       "journal_path": str(tmp_path / "journal.sqlite")})
        assert len(attempts) == 3
        assert waits == [5, 5]
        assert [m["type"] for m in sent] == ["snapshot"]
        assert resources[-1].execute("SELECT count(*) FROM commands").fetchone()[0] == 0
        assert not (tmp_path / "command.tsv").exists()
    finally:
        for resource in resources:
            resource.close()
