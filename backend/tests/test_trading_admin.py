"""Operator permission changes must leave broker and command facts intact."""

import pytest
from alerts.trading import admin
from alerts.trading import models as m
from test_trading_commands import snapshot


@pytest.mark.parametrize("action,enabled", [("enable-demo", True), ("disable-demo", False)])
def test_demo_permission_switch_preserves_broker_facts(database, monkeypatch, action, enabled):
    facts = snapshot().model_dump()
    with database.begin() as db:
        row = m.Account(identity=facts["identity"], token_hash="test", enabled=not enabled,
                        snapshot=facts, generation=7, sequence=12)
        db.add(row)
        db.flush()
        account_id = row.id
    monkeypatch.setattr(admin, "bootstrap", lambda: None)
    monkeypatch.setattr("sys.argv", ["admin", action, "--account-id", account_id])
    admin.main()
    with database.begin() as db:
        row = db.get(m.Account, account_id)
        assert row.enabled is enabled
        assert row.snapshot == facts
        assert (row.generation, row.sequence) == (7, 12)


@pytest.mark.parametrize("action", ["enable-demo", "disable-demo"])
def test_permission_switch_rejects_live_binding(database, monkeypatch, action):
    identity = snapshot().identity.model_dump()
    identity["environment"] = "live"
    with database.begin() as db:
        row = m.Account(identity=identity, token_hash="test", enabled=False)
        db.add(row)
        db.flush()
        account_id = row.id
    monkeypatch.setattr(admin, "bootstrap", lambda: None)
    monkeypatch.setattr("sys.argv", ["admin", action, "--account-id", account_id])
    with pytest.raises(ValueError, match="Demo binding required"):
        admin.main()
    with database.begin() as db:
        assert not db.get(m.Account, account_id).enabled
