from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import models as m
from alerts.trading import workflow
from sqlalchemy import event
from test_trading_commands import snapshot


def seed(db, count):
    snap = snapshot().model_dump(mode="json")
    acct = m.Account(identity=snap["identity"], snapshot=snap, token_hash="sample", enabled=True)
    db.add(acct)
    db.flush()
    for n in range(count + 2):
        state = (
            "archived"
            if n == count
            else "direct"
            if n > count
            else ("draft", "active", "completed")[n % 3]
        )
        p = m.Plan(
            account_id=acct.id,
            state=state,
            version=1,
            approved_version=None if state == "draft" else 1,
        )
        db.add(p)
        db.flush()
        db.add(
            m.Revision(
                account_id=acct.id,
                plan_id=p.id,
                version=1,
                digest="a" * 64,
                spec={"title": "test", "steps": [], "expires_at": snap["captured_at"] + 100000},
            )
        )
    db.flush()
    return acct


@pytest.mark.parametrize("count", [20, 47, 500])
def test_summary_paging(database, count):
    with database.begin() as db:
        acct = seed(db, count)
        reads = []
        event.listen(
            db.connection(), "before_cursor_execute", lambda c, cur, sql, *args: reads.append(sql)
        )
        first = workflow.page(db, acct)
        assert len(reads) <= 12
        assert len(first["plans"]) == 20
        assert sum(first["page"]["counts"].values()) == count
        assert len({p["workflow"]["group"] for p in first["plans"]}) == 3
        ids = {p["id"] for p in first["plans"]}
        cursor = first["page"]["cursor"]
        while cursor:
            data = workflow.page(db, acct, cursor=cursor, limit=100)
            ids.update(p["id"] for p in data["plans"])
            cursor = data["page"]["cursor"]
        assert len(ids) == count
        if count > 20:
            db.get(m.Plan, first["plans"][0]["id"]).state = "archived"
            db.flush()
            with pytest.raises(CapabilityError, match="列表"):
                workflow.page(db, acct, cursor=first["page"]["cursor"])


@pytest.mark.parametrize(
    "state,phase",
    [
        ("draft", "review"),
        ("approved", "start"),
        ("paused_entries", "paused"),
        ("expired", "expired"),
        ("transferred", "transferred"),
        ("released", "released"),
        ("completed", "completed"),
    ],
)
def test_phase_and_unknown_precedence(state, phase):
    p = SimpleNamespace(state=state, version=1, approved_version=None if state == "draft" else 1)
    assert workflow.classify(p, {}, [], [], [], False, False)[1] == phase
    assert workflow.classify(p, {}, ["unknown"], [], [], False, False)[1] == "unknown"
