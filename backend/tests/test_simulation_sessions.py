import pytest
from alerts.capabilities.context import CapabilityError
from alerts.config import settings
from alerts.simulation.sessions import SimulationRequest, run
from alerts.trading import models as m


def test_interactive_isolated_restart(database, monkeypatch):
    from alerts.simulation.example import example

    q = SimulationRequest(action="create", version=0, idempotency_key="initial")
    with pytest.raises(CapabilityError):
        run(None, q)
    monkeypatch.setattr(settings, "oms_development_simulation", True)
    current = run(None, q)
    assert run(None, q) == current
    ids = {k: current[k] for k in ("account_id", "session_id")}

    def do(action, **params):
        nonlocal current
        req = SimulationRequest(
            **ids,
            action=action,
            params=params,
            version=current["version"],
            idempotency_key=str(current["version"]) + action,
        )
        current = run(None, req)
        if action != "inspect":
            assert run(None, req) == current
        return current.get("result")

    do("inspect")
    assert current["state"]["id"] == ids["account_id"]
    assert current["state"]["capture_sources"]["EURUSD"]["revision_id"] == "rev"
    do("pause")
    with pytest.raises(CapabilityError):
        do("quote", bid="1.1", ask="1.10010")
    do("resume")
    p = do("save", expected_version=0, idempotency_key="draft", spec=example(True))
    auth = do("preview", plan_id=p["id"])["activation"]
    activation=dict(
        plan_id=p["id"],
        version=1,
        digest=p["digest"],
        idempotency_key="approve",
        token=auth["token"],
        expires=auth["expires"],
    )
    key=str(current["version"])+"activate"
    do("activate",**activation)
    lookup=SimulationRequest(**ids,action="lookup",version=0,params=activation,idempotency_key=key)
    assert run(None,lookup)=={"found":True,"plan_id":p["id"]}
    with pytest.raises(CapabilityError):
        run(None,lookup.model_copy(update={"params":{**activation,"plan_id":"other"}}))
    assert len(current["actions"]) == 3
    do("quote", bid="1.10190", ask="1.10200")
    assert not current["actions"]
    do("quote", bid="1.10410", ask="1.10420")
    assert len(current["actions"]) == 3
    do("quote", bid="1.10800", ask="1.10810")
    do("inspect")
    assert not current["state"]["snapshot"]["orders"]
    assert current["state"]["plans"][0]["workflow"]["group"] == "ended"
    with database.begin() as db:
        db.get(m.Simulation,ids["session_id"]).updated_at-=1800001
    do("inspect")
    assert current["status"]=="paused"
    do("end")
    with database.begin() as db:
        assert not db.get(m.Simulation, ids["session_id"]).checkpoint
        for model in (m.Account, m.Command, m.Plan, m.Position, m.Event, m.Grant):
            assert not db.query(model).count()


def test_agent_share_revocation_and_racing_controls(database, monkeypatch):
    from types import SimpleNamespace

    from alerts.storage import AgentCredential, now_ms
    from pydantic import ValidationError

    monkeypatch.setattr(settings, "oms_development_simulation", True)
    monkeypatch.setattr(settings, "oms_simulation_agents", frozenset({"tester"}))
    ctx = SimpleNamespace(agent_id="tester", token_hash="synthetic")
    with database.begin() as db:
        db.add(
            AgentCredential(
                token_hash=ctx.token_hash,
                agent_id=ctx.agent_id,
                scopes=["trading:validate"],
                expires_at=now_ms() + 90000,
            )
        )
    r = run(None, SimulationRequest(action="create", idempotency_key="new", version=0))
    ids = {k: r[k] for k in ("session_id", "account_id")}
    query = SimulationRequest(**ids, action="inspect", idempotency_key="read", version=1)
    with pytest.raises(CapabilityError):
        run(ctx, query)
    with pytest.raises(ValidationError):
        SimulationRequest(**{**query.model_dump(), "account_id": "real"})
    run(
        None,
        SimulationRequest(
            **ids, action="share", params=dict(agent="tester"), version=1, idempotency_key="share"
        ),
    )
    assert run(ctx, query)["version"] == 2
    pause = SimulationRequest(**ids, action="pause", version=2, idempotency_key="pause")
    run(ctx, pause)
    with pytest.raises(CapabilityError, match="刷新"):
        run(None, pause)
    with pytest.raises(CapabilityError, match="参数"):
        run(ctx, pause.model_copy(update={"action": "end"}))
    with database.begin() as db:
        db.get(AgentCredential, ctx.token_hash).revoked_at = now_ms()
    with pytest.raises(CapabilityError):
        run(ctx, pause)


def test_incomplete_checkpoint_preserves_read_only_view(database, monkeypatch):
    monkeypatch.setattr(settings, "oms_development_simulation", True)
    created = run(None, SimulationRequest(action="create", version=0, idempotency_key="restore"))
    ids = {k: created[k] for k in ("account_id", "session_id", "version")}
    with database.begin() as db:
        row = db.get(m.Simulation, ids["session_id"])
        row.checkpoint = {k: v for k, v in row.checkpoint.items() if k != "at"}
        saved = row.checkpoint
    view = run(None, SimulationRequest(**ids, action="inspect", idempotency_key="inspect"))
    assert view["version"] == created["version"]
    with pytest.raises(CapabilityError, match="无法续跑"):
        run(None, SimulationRequest(**ids, action="quote", idempotency_key="quote",
                                    params=dict(bid="1.10000", ask="1.10010")))
    with database.begin() as db:
        row = db.get(m.Simulation, ids["session_id"])
        assert row.version == ids["version"] and row.checkpoint == saved
