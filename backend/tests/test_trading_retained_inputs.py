import pytest
from alerts.composite_inputs import rows
from alerts.trading import models as m
from alerts.trading.references import pinned, requirements
from test_composite_preparation import answer, ready, worker


@pytest.mark.parametrize("days", [31, 91])
def test_unknown_command_keeps_previous_version_until_reconciled(database, monkeypatch, days):
    revision = ready(database, monkeypatch)
    job = worker.claim(revision)
    worker.commit(job, answer(job))
    start = job["start"]
    with database.begin() as db:
        db.add(m.Account(id="a", identity={}, token_hash="a"))
        db.flush()
        db.add(m.Plan(id="p", account_id="a", version=2, approved_version=2, state="paused"))
        db.flush()
        for version, key in enumerate((revision, "new"), 1):
            spec = {"steps": [{"id": "s", "condition": {"market": {"revision_id": key}}}]}
            db.add(m.Revision(plan_id="p", account_id="a", version=version, spec=spec, digest="x"))
        db.flush()
        command = m.Command(account_id="a", plan_id="p", version=1, step_id="s", request_id="r",
                            intent_hash="h", payload={}, expires_at=1, state="unknown")
        db.add(command)
        db.flush()
        assert pinned(db) == {revision, "new"}
        assert not list(requirements(db, ["b"]))
        args = (db, revision, start, start + 60000)
        opts = dict(now=start + days * 86400000, input_revision=1)
        assert not list(rows(*args, **opts))
        assert len(list(rows(*args, **opts, retained=True))) == 1
        command.state = "rejected"
        db.flush()
        assert pinned(db) == {"new"}
        db.get(m.Plan, "p").state = "expired"
        db.flush()
        assert not pinned(db)
        with pytest.raises(ValueError, match="dependency"):
            list(rows(*args, **opts, retained=True))
