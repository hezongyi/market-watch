import pytest
from alerts.trading import gateway
from alerts.trading import models as m
from alerts.trading.bridge import digest_token
from alerts.trading.domain import CapabilityError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from test_trading_commands import snapshot


def test_gateway_owns_only_selected_demo(database, monkeypatch):
    snap = snapshot()
    with database.begin() as db:
        a = m.Account(
            identity=snap.identity.model_dump(),
            snapshot=snap.model_dump(),
            generation=1,
            sequence=1,
            enabled=True,
            observed_at=1,
            token_hash=digest_token("fixture"),
        )
        db.add(a)
        db.flush()
        aid = a.id
    monkeypatch.setattr(gateway.settings, "oms_gateway_accounts", frozenset([aid]))
    public = FastAPI()
    public.include_router(gateway.bridge_router())
    path = f"/api/trading/bridge/{aid}"
    headers = {"X-Bridge-Token": "fixture"}
    with TestClient(gateway.app) as client:
        assert client.get("/readyz").status_code == 200
        assert client.get("/openapi.json").status_code == 404
        assert client.get("/api/trading/state").status_code == 404
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(path, headers=headers):
            pytest.fail("unassigned")
        with database.begin() as db:
            gateway.set_owner(db, aid, dedicated=True)
        with (
            pytest.raises(WebSocketDisconnect),
            TestClient(public).websocket_connect(path, headers=headers),
        ):
            pytest.fail("old endpoint")
        with client.websocket_connect(path, headers=headers) as ws:
            assert ws.receive_json() == {
                "type": "hello",
                "generation": 2,
                "protocol": "mw-mt4-v1",
                "recover_m1": True,
            }
            ws.send_json({"type": "snapshot", "body": snapshot().model_dump()})
            assert ws.receive_json() == {"type": "ack", "for": "snapshot"}
        with database.begin() as db:
            gateway.set_owner(db, aid, dedicated=False)
            assert db.get(m.Account, aid).generation == 2
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(path, headers=headers):
            pytest.fail("rolled back")


def test_gateway_refuses_non_demo(database, monkeypatch):
    with database.begin() as db:
        a = m.Account(identity={"environment": "live"}, snapshot={}, token_hash="fixture")
        db.add(a)
        db.flush()
        aid = a.id
        with pytest.raises(CapabilityError):
            gateway.set_owner(db, aid, dedicated=True)
    monkeypatch.setattr(gateway.settings, "oms_gateway_accounts", frozenset([aid]))
    with pytest.raises(RuntimeError, match="non-demo"), TestClient(gateway.app):
        pytest.fail("startup should fail")


def test_gateway_only_routes_one_account(tmp_path):
    from pathlib import Path
    from uuid import uuid4

    from deploy.ubuntu.oms_gateway import render

    a = str(uuid4())
    template = (
        Path(__file__).resolve().parents[2] / "deploy/ubuntu/development-tls.conf"
    ).read_text()
    conf, overlay = render([a], template, tmp_path)
    assert conf.count("location = /api/trading/bridge/") == 1
    assert f"location = /api/trading/bridge/{a} " in conf
    assert "proxy_pass http://development_web;" in conf
    assert set(overlay["services"]) == {"tls", "oms-gateway"}
    assert "ports" not in overlay["services"]["oms-gateway"]
    with pytest.raises(ValueError):
        render(["bad"], template, tmp_path)
