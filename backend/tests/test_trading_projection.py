from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import models as m
from alerts.trading import service
from sqlalchemy import event
from test_trading_commands import snapshot


def test_no_worker_no_new_risk_even_without_monitoring(database, monkeypatch):
    from alerts import runtime_health as health
    from alerts.storage import Preference
    from alerts.trading.supervision import require_runtime

    monkeypatch.setattr(health.settings, "trading_runtime_enabled", False)
    with database.begin() as db:
        db.query(Preference).filter_by(key=health.key("trading_management")).delete()
        with pytest.raises(CapabilityError, match="trading_management"):
            require_runtime(db, {"steps": []})


@pytest.mark.parametrize("count", [2, 10, 30])
def test_projection_cost_and_revocation(database, count):
    ctx = SimpleNamespace(agent_id="viewer")
    snap = snapshot().model_dump(mode="json")
    with database.begin() as db:
        for i in range(count):
            db.add(m.Account(id=str(i), identity=snap["identity"], snapshot=snap, token_hash=str(i)))
        db.flush()
        db.add_all(m.Grant(agent_id=ctx.agent_id, account_id=str(i)) for i in range(count))
        db.flush()
        reads = []
        event.listen(db.connection(), "before_cursor_execute", lambda c, cur, sql, *a: reads.append(sql))
        items = service.projections(db, ctx)
        overview, = service.projections(db, ctx, "0")
        assert len(reads) == 2
        assert len(items) == count
        assert overview["snapshot"]["equity"] == snap["equity"]
        assert all("history" not in item["snapshot"] for item in [*items, overview])
        db.delete(db.get(m.Grant, (ctx.agent_id, "0")))
        db.flush()
        with pytest.raises(CapabilityError):
            service.projections(db, ctx, "0")
