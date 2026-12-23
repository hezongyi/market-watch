from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import models as m
from alerts.trading import workflow
from sqlalchemy import event
from test_trading_commands import snapshot
from test_trading_mcp import trading_client as trading_client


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


def test_combined_activation_and_recovery(trading_client, database, monkeypatch):
    from alerts.trading import entry_preparation
    from test_trading_entry_modes import pending_spec

    client, aid = trading_client
    client.cookies.set("session", "browser")
    headers = {
        "X-CSRF-Token": "csrf",
        "X-OMS-Workflow": "1",
        "X-OMS-Entry": "2",
        "X-OMS-Scale": "1",
        "X-OMS-Exit": "2",
    }

    def post(endpoint, body):
        return client.post("/api/trading/" + endpoint, headers=headers, json=body)

    draft = post(
        "plans",
        dict(account_id=aid, expected_version=0, spec=pending_spec(), idempotency_key="new"),
    ).json()
    ref = dict(account_id=aid, plan_id=draft["id"])
    reviewed = post("preview-entry", ref).json()
    activation = reviewed["activation"]
    body = dict(
        **ref,
        token=activation["token"],
        expires=activation["expires"],
        version=1,
        digest=draft["digest"],
        idempotency_key="once",
    )
    path = f"plans/{draft['id']}/approve-and-start"
    assert post(path, dict(body, expires=1)).status_code == 409
    with monkeypatch.context() as patch:

        def interrupt(*args):
            raise CapabilityError("FAIL", "fail after approval")

        patch.setattr(entry_preparation, "start", interrupt)
        assert post(path, body).status_code == 409
    with database.begin() as db:
        assert db.get(m.Plan, draft["id"]).approved_version is None
        assert not db.query(m.Event).filter_by(kind="plan_approved").count()
    assert not post("requests/lookup", body).json()["found"]
    first = post(path, body)
    assert first.status_code == 200, first.text
    assert first.json()["state"] == "active"
    assert post("requests/lookup", body).json()["found"]
    assert post(path, body).json() == first.json()
    assert post(path, dict(body, idempotency_key="twice")).status_code == 409
    assert post(path, dict(body, expires=2)).status_code == 409
    with database.begin() as db:
        assert db.query(m.Event).filter_by(kind="plan_approved").count() == 1
        assert db.query(m.Event).filter_by(kind="plan_control").count() == 1
        assert db.query(m.Command).count() == 0
    result = client.get("/api/trading/plans/summary", params=dict(account_id=aid), headers=headers)
    assert result.json()["page"]["watching_total"] == 1
