"""Local diagnostics reads real files without exposing credentials or changing journals."""

import json
import os

from test_trading_commands import snapshot

from adapters.mt4.agent.diagnostics import inspect
from adapters.mt4.agent.journal import Journal


def test_diagnostics_redacts_private_facts_and_never_creates_or_rewrites(tmp_path):
    snap = snapshot().model_dump()
    config = dict(identity=snap["identity"], terminal_files=str(tmp_path), token="secret-token",
                  url="wss://secret.invalid/private", journal_path=str(tmp_path / "journal.sqlite"))
    missing = inspect(config)
    assert not missing["journal"]["exists"]
    assert not (tmp_path / "journal.sqlite").exists()
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snap))
    os.utime(path, (100, 100))
    journal = Journal(config["journal_path"])
    journal.close()
    before = path.read_bytes()
    report = inspect(config, at=120)
    assert report["snapshot"]["identity_matches"]
    assert not report["snapshot"]["fresh_file"]
    assert report["journal"] == {"exists": True, "commands": 0, "awaiting_result": 0}
    text = json.dumps(report)
    for private in (config["token"], config["url"], snap["identity"]["login"], str(tmp_path)):
        assert private not in text
    assert path.read_bytes() == before
    assert not (tmp_path / "agent.lock").exists()
    journal = Journal(config["journal_path"])
    with journal.db:
        journal.db.execute("INSERT INTO commands VALUES ('fixture','hash','{}',?)",
                           (json.dumps({"state": "executing"}),))
    journal.close()
    assert inspect(config, at=120)["journal"]["awaiting_result"] == 1
