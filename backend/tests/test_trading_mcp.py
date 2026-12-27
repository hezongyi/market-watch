"""HTTP session/CSRF and actual shared MCP write-operation authorization."""

import time

import pytest
from alerts.api import authenticated, digest
from alerts.capabilities.actions import build_registry
from alerts.capabilities.context import CallContext, CapabilityError
from alerts.mcp.adapter import write_operation
from alerts.storage import AgentCredential, LoginSession, now_ms
from alerts.trading import models as m
from alerts.trading.api import router
from alerts.trading.archive import Writer
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_trading_commands import intent, snapshot


@pytest.fixture
def trading_client(database):
    snap = snapshot()
    with database.begin() as db:
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=digest("bridge-token"),
                         snapshot=snap.model_dump(), enabled=True, observed_at=now_ms(), generation=1, sequence=1)
        db.add(acct)
        db.flush()
        aid = acct.id
        db.add(LoginSession(token_hash=digest("browser"), csrf="csrf", expires=now_ms() + 60_000))
        db.add(m.Grant(agent_id="mobile-session", account_id=aid, write=True))
        db.add(m.Grant(agent_id="test-assistant", account_id=aid, write=True))
        db.add(AgentCredential(token_hash=digest("assistant"), agent_id="test-assistant",
                               scopes=["trading:read", "trading:write"], expires_at=now_ms() + 60_000))
    app = FastAPI()
    app.include_router(router(authenticated))
    with TestClient(app, base_url="https://testserver") as client:
        yield client, aid


def test_session_csrf_account_grant_and_mcp_cannot_self_approve(trading_client, database):
    client, aid = trading_client
    assert client.get("/api/trading/accounts").status_code == 401
    client.cookies.set("session", "browser")
    response = client.get("/api/trading/accounts")
    item, = response.json()["items"]
    assert item["id"] == aid and item["display_login"] == "123456"
    assert item["identity"]["login"] == "••••456"
    assert "no-store" in response.headers["Cache-Control"]
    state = client.get("/api/trading/state", params={"account_id": aid}).json()
    assert "display_login" not in state and state["identity"]["login"] == "••••456"
    spec = {"title": "HTTP/MCP demo", "expires_at": now_ms() + 60_000,
            "max_account_risk_usd": "400", "steps": [{"id": "entry", "intent": intent()}]}
    query = {"account_id": aid, "expected_version": 0, "idempotency_key": "draft", "spec": spec}
    assert client.post("/api/trading/plans", json=query).status_code == 403
    ctx = CallContext("test-assistant", digest("assistant"), frozenset({"trading:read", "trading:write"}),
                      "test", time.monotonic() + 60)
    registry = build_registry()
    save = registry.resolve("trading_save_plan", ctx.scopes)
    draft = write_operation(ctx, save, save.input_model.model_validate(query))
    submit = registry.resolve("trading_submit_command", ctx.scopes)
    submit_query = {"account_id": aid, "plan_id": draft["id"], "version": 1,
                    "step_id": "entry", "idempotency_key": "execution"}
    with pytest.raises(CapabilityError, match="approved"):
        write_operation(ctx, submit, submit.input_model.model_validate(submit_query))
    with pytest.raises(CapabilityError):
        registry.resolve("trading_approve_plan", ctx.scopes)
    confirm = {"account_id": aid, "plan_id": draft["id"], "version": 1,
               "digest": draft["digest"], "idempotency_key": "approve"}
    assert client.post("/api/trading/approve", json=confirm).status_code == 403
    response = client.post("/api/trading/approve", json=confirm, headers={"X-CSRF-Token": "csrf"})
    assert response.status_code == 200, response.text
    command = write_operation(ctx, submit, submit.input_model.model_validate(submit_query))
    via_http = client.post("/api/trading/commands", json=submit_query, headers={"X-CSRF-Token": "csrf"})
    assert via_http.status_code == 200
    assert via_http.json()["id"] == command["id"]
    assert via_http.json()["state"] == "accepted"
    with database.begin() as db:
        db.delete(db.get(m.Grant, ("mobile-session", aid)))
        db.delete(db.get(m.Grant, ("test-assistant", aid)))
    assert client.get("/api/trading/accounts").json() == {"items": []}
    assert client.get("/api/trading/state", params={"account_id": aid}).status_code == 403
    with pytest.raises(CapabilityError, match="granted"):
        write_operation(ctx, save, save.input_model.model_validate(query))
    with pytest.raises(CapabilityError, match="granted"):
        write_operation(ctx, save, save.input_model.model_validate({**query, "idempotency_key": "other"}))


def test_trend_preview_http_is_read_only_and_checks_both_anchors(trading_client, database, monkeypatch):
    from decimal import Decimal

    from alerts.trading import managed_exit, market_basis
    from sqlalchemy import select

    client, aid = trading_client
    with database.begin() as db:
        db.get(m.Grant, ("mobile-session", aid)).write = False
    client.cookies.set("session", "browser")
    headers = {"X-CSRF-Token": "csrf"}
    binding = dict(composite_id="eur", revision_id="r", calendar="ny17")
    bars = [dict(start=i, end=i+1, open="1.07550", high="1.07800", low="1.07500", close="1.07700",
                 complete=True, source_confirmed=True) for i in range(1, 5)]
    monkeypatch.setattr(market_basis, "sources", lambda *_: {"EURUSD": binding})
    monkeypatch.setattr(managed_exit, "candles_covering", lambda *_: bars)
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *_: iter(()))
    body = dict(account_id=aid, symbol="EURUSD", module="entry", timeframe="H4", **binding,
                points=[dict(start=1, field="low", price="1.07500"), dict(start=3, field="price", price="1.07700")],
                tick="0.00001", latest=4, count=4,
                ohlc=[[bars[i][k] for k in ("open", "high", "low", "close")] for i in (0, 2)])
    path = "/api/trading/trend-preview"
    for module in ("entry", "protection", "add", "exit"):
        result = client.post(path, headers=headers, json=dict(body, module=module))
        assert result.status_code == 200, result.text
        projection = result.json()
        assert Decimal(projection.pop("value")) == Decimal("1.07800")
        assert projection == dict(timeframe="H4", latest=4, count=4, revision_id="r")
    bars[2]["open"] = "1.07551"  # A manual price still depends on its original candle.
    changed = client.post(path, headers=headers, json=body)
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "DRAWING_BINDING_CHANGED"
    with database.begin() as db:
        assert db.scalar(select(m.Plan.id)) is None and db.scalar(select(m.Command.id)) is None
        db.delete(db.get(m.Grant, ("mobile-session", aid)))
    assert client.post(path, headers=headers, json=body).status_code == 403


def test_state_read_uses_unlocked_account_authorization(trading_client, monkeypatch):
    from alerts.storage import now_ms
    from alerts.trading import service

    client, aid = trading_client
    client.cookies.set("session", "browser")
    created = client.post("/api/trading/plans", headers={"X-CSRF-Token": "csrf"}, json={
        "account_id": aid, "expected_version": 0, "idempotency_key": "unlocked-read-plan",
        "spec": {"title": "Read fixture", "expires_at": now_ms() + 60_000,
                 "max_account_risk_usd": "400", "steps": [{"id": "entry", "intent": intent()}]},
    })
    assert created.status_code == 200, created.text
    original = service.account

    def reject_locked_read(db, account_id, ctx=None, *, write=False, allow_unknown=False):
        if not write:
            raise AssertionError("read-only state must not acquire the bridge account lock")
        return original(db, account_id, ctx, write=write, allow_unknown=allow_unknown)

    monkeypatch.setattr(service, "account", reject_locked_read)
    response = client.get("/api/trading/state", params={"account_id": aid})
    assert response.status_code == 200, response.text
    plans = client.get("/api/trading/plans", params={"account_id": aid, "plan_offset": 0})
    assert plans.status_code == 200, plans.text
    detail = client.get(f"/api/trading/plans/{created.json()['id']}", params={"account_id": aid})
    assert detail.status_code == 200, detail.text


def test_plan_page_new_draft_and_draft_archive_avoid_account_lock(trading_client, monkeypatch):
    from alerts.storage import now_ms
    from alerts.trading import service

    client, aid = trading_client
    client.cookies.set("session", "browser")
    headers = {"X-CSRF-Token": "csrf"}

    def reject_account_lock(*args, **kwargs):
        raise AssertionError("database-only plan operation must not lock the broker account row")

    monkeypatch.setattr(service, "account", reject_account_lock)
    spec = {"title": "Draft-only fixture", "expires_at": now_ms() + 60_000,
            "max_account_risk_usd": "400", "steps": [{"id": "entry", "intent": intent()}]}
    response = client.post("/api/trading/plans", headers=headers, json={
        "account_id": aid, "expected_version": 0, "idempotency_key": "unlocked-draft", "spec": spec,
    })
    assert response.status_code == 200, response.text
    draft = response.json()
    edited = client.post("/api/trading/plans", headers=headers, json={
        "account_id": aid, "plan_id": draft["id"], "expected_version": draft["version"],
        "idempotency_key": "unlocked-draft-edit", "spec": spec,
    })
    assert edited.status_code == 200, edited.text
    draft = edited.json()
    page = client.get("/api/trading/plans", params={"account_id": aid, "plan_offset": 0})
    assert page.status_code == 200, page.text
    assert [plan["id"] for plan in page.json()["plans"]] == [draft["id"]]

    archived = client.post("/api/trading/control", headers=headers, json={
        "account_id": aid, "plan_id": draft["id"], "version": draft["version"],
        "control": "archive", "idempotency_key": "unlocked-archive",
    })
    assert archived.status_code == 200, archived.text
    assert archived.json()["state"] == "archived"
    repeated = client.post("/api/trading/control", headers=headers, json={
        "account_id": aid, "plan_id": draft["id"], "version": draft["version"],
        "control": "archive", "idempotency_key": "unlocked-archive",
    })
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == archived.json()
    duplicate_page = client.post("/api/trading/control", headers=headers, json={
        "account_id": aid, "plan_id": draft["id"], "version": draft["version"],
        "control": "archive", "idempotency_key": "unlocked-archive-from-second-page",
    })
    assert duplicate_page.status_code == 200, duplicate_page.text
    assert duplicate_page.json()["state"] == "archived"


def test_mcp_draft_create_and_archive_use_unlocked_account_authorization(trading_client, monkeypatch):
    from alerts.trading import service

    _, aid = trading_client
    ctx = CallContext("test-assistant", digest("assistant"),
                      frozenset({"trading:read", "trading:write"}), "test", time.monotonic() + 60)
    registry = build_registry()

    def reject_account_lock(*args, **kwargs):
        raise AssertionError("database-only MCP plan operation must not lock the broker account row")

    monkeypatch.setattr(service, "account", reject_account_lock)
    save = registry.resolve("trading_save_plan", ctx.scopes)
    draft = write_operation(ctx, save, save.input_model.model_validate({
        "account_id": aid, "expected_version": 0, "idempotency_key": "mcp-unlocked-draft",
        "spec": {"title": "MCP draft-only fixture", "expires_at": now_ms() + 60_000,
                 "max_account_risk_usd": "400", "steps": [{"id": "entry", "intent": intent()}]},
    }))
    edited = write_operation(ctx, save, save.input_model.model_validate({
        "account_id": aid, "plan_id": draft["id"], "expected_version": draft["version"],
        "idempotency_key": "mcp-unlocked-draft-edit", "spec": {"title": "MCP draft-only fixture",
        "expires_at": now_ms() + 60_000, "max_account_risk_usd": "400",
        "steps": [{"id": "entry", "intent": intent()}]},
    }))
    draft = edited
    archive = registry.resolve("trading_control_plan", ctx.scopes)
    query = archive.input_model.model_validate({"account_id": aid, "plan_id": draft["id"],
        "version": draft["version"], "control": "archive", "idempotency_key": "mcp-unlocked-archive"})
    result = write_operation(ctx, archive, query)
    assert result["state"] == "archived"
    assert write_operation(ctx, archive, query) == result


def test_installed_application_exposes_trading_routes(trading_client):
    from alerts.api import app

    client = TestClient(app, base_url="https://testserver")
    assert client.get("/api/trading/accounts").status_code == 401
    client.cookies.set("session", "browser")
    response = client.get("/api/trading/accounts")
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["id"] == trading_client[1]
    client.close()


def test_direct_open_risk_and_receipt_are_account_scoped(trading_client, database):
    client, aid = trading_client
    path = "/api/trading/direct-open"
    params = {"account_id": aid, "request_key": "ticket-risk"}
    assert client.get(path, params=params).status_code == 401
    client.cookies.set("session", "browser")
    state = client.get(path, params=params)
    assert state.status_code == 200, state.text
    assert "no-store" in state.headers["Cache-Control"]
    assert state.json()["direct_entry"]["current_risk_usd"] == "0"
    assert state.json()["command"] is None
    assert state.json()["enabled"] is True
    assert state.json()["observed_at"] > 0
    assert state.json()["snapshot"]["captured_at"] > 0
    assert state.json()["snapshot"]["ea_online"] is True
    assert state.json()["snapshot"]["broker_online"] is True

    body = {"account_id": aid, "idempotency_key": "ticket-risk", "symbol": "EURUSD",
            "order_type": "buy", "sl": "1.09610", "tp": "1.10810", "risk_usd": "18"}
    headers = {"X-CSRF-Token": "csrf"}
    assert client.post(path, json=body).status_code == 403
    assert client.post(path, json={**body, "risk_usd": "0"}, headers=headers).status_code == 422
    too_high = client.post(path, json={**body, "risk_usd": "51"}, headers=headers)
    assert too_high.status_code == 409
    assert too_high.json()["detail"]["code"] == "RISK_LIMIT"
    quote = state.json()["snapshot"]["quotes"]["EURUSD"]
    rule = state.json()["snapshot"]["instruments"][0]
    review = {"price": quote["ask"], "observed_at": quote["observed_at"],
              "rule_version": rule["version"], "lots": "0.03"}
    old = {**review, "observed_at": now_ms() - 20000}
    expired = client.get(path, params={**params, "quote_observed_at": old["observed_at"]})
    assert expired.json()["request_not_accepted"] is True
    assert client.post(path, json={**body, "review": old}, headers=headers).json()["detail"]["code"] == "QUOTE_STALE"
    shifted = {**review, "price": "1.10100"}
    assert client.post(path, json={**body, "review": shifted}, headers=headers).json()["detail"]["code"] == "DEVIATION_LIMIT"
    body["review"] = review
    result = client.post(path, json=body, headers=headers)
    assert result.status_code == 200, result.text
    cmd = result.json()
    assert cmd["payload"]["lots"] == "0.03"
    assert cmd["payload"]["max_loss_usd"] == "18"
    assert client.post(path, json=body, headers=headers).json()["id"] == cmd["id"]
    assert client.post(path, json={**body, "risk_usd": "19"}, headers=headers).status_code == 409
    state = client.get(path, params=params).json()
    assert state["command"]["id"] == cmd["id"]
    recovered = client.get(path, params={**params, "quote_observed_at": old["observed_at"]}).json()
    assert recovered["command"]["id"] == cmd["id"]
    assert recovered["request_not_accepted"] is False
    assert "COMMAND_PENDING" in state["blockers"]
    with database.begin() as db:
        row = db.get(m.Command, cmd["id"])
        row.state = "unknown"
    assert client.get(path, params=params).json()["command"]["state"] == "unknown"
    assert client.post(path, json=body, headers=headers).json()["id"] == cmd["id"]
    assert client.post(path, json={**body, "idempotency_key": "new-risk"}, headers=headers).status_code == 409
    with database.begin() as db:
        db.delete(db.get(m.Grant, ("mobile-session", aid)))
    assert client.get(path, params=params).status_code == 403


def test_websocket_dispatches_committed_command_and_requires_broker_facts(trading_client, database):
    from alerts.trading.api import bridge_router
    from alerts.trading.domain import digest as intent_digest

    client, aid = trading_client
    client.app.include_router(bridge_router())
    with database.begin() as db:
        db.get(m.Account, aid).observed_at = 1
    with client.websocket_connect(f'/api/trading/bridge/{aid}', headers={'X-Bridge-Token': 'bridge-token'}) as ws:
        hello = ws.receive_json()
        assert hello['protocol'] == 'mw-mt4-v1'
        ws.send_json({'type': 'snapshot', 'body': snapshot().model_dump()})
        assert ws.receive_json() == {'type': 'ack', 'for': 'snapshot'}
        client.cookies.set('session', 'browser')
        headers = {'X-CSRF-Token': 'csrf'}
        q = {'account_id': aid, 'expected_version': 0, 'idempotency_key': 'websocket-plan',
             'spec': {'title': 'websocket demo', 'expires_at': now_ms() + 60000, 'max_account_risk_usd': '400',
                      'steps': [{'id': 'entry', 'intent': intent()}]}}
        p = client.post('/api/trading/plans', json=q, headers=headers).json()
        confirm = {'account_id': aid, 'plan_id': p['id'], 'version': 1, 'digest': p['digest'], 'idempotency_key': 'approve-ws'}
        assert client.post('/api/trading/approve', json=confirm, headers=headers).status_code == 200
        submitted = client.post('/api/trading/commands', json={'account_id': aid, 'plan_id': p['id'],
            'version': 1, 'step_id': 'entry', 'idempotency_key': 'execute-ws'}, headers=headers).json()
        frame = ws.receive_json()
        assert frame['command_id'] == submitted['id']
        with database() as db:
            assert db.get(m.Command, submitted['id']).state == 'dispatched'
        order = {'ticket': 'synthetic-ticket', 'symbol': 'EURUSD', 'order_type': 'buy', 'lots': '0.10',
                 'open_price': '1.10010', 'sl': '0', 'tp': '1.12000', 'status': 'position', 'broker_time': 'native'}
        ws.send_json({'type': 'receipt', 'body': {'command_id': submitted['id'], 'state': 'succeeded',
            'evidence': {'order': order, 'broker_verified': True, 'intent_hash': intent_digest(frame['payload'])}}})
        assert ws.receive_json()['for'] == 'receipt'
        result = client.get('/api/trading/commands/' + submitted['id'], params={'account_id': aid}).json()
        assert result['state'] == 'unknown'
        assert result['result']['protection_violations'] == ['initial_protection_missing']


def test_live_switch_and_account_scoped_mcp(trading_client, database):
    client, demo = trading_client
    client.cookies.set("session", "browser")
    headers = {"X-CSRF-Token": "csrf"}
    ctx = CallContext("test-assistant", digest("assistant"), frozenset({"trading:read", "trading:write"}),
                      "test", time.monotonic() + 60)
    registry = build_registry()
    discover = registry.resolve("trading_list_accounts", ctx.scopes)
    with database.begin() as db:
        facts = snapshot().model_dump()
        facts["identity"]["environment"] = "live"
        a = m.Account(identity=facts["identity"], snapshot=facts, observed_at=now_ms(), token_hash="isolated-live")
        db.add(a)
        db.flush()
        live = a.id
        db.add(m.Grant(agent_id="mobile-session", account_id=live, write=True))
        assert [r["id"] for r in discover.handler(ctx, discover.input_model(), db)["items"]] == [demo]
        db.add(m.Grant(agent_id="test-assistant", account_id=live, write=True))
    def call(name, **args):
        tool = registry.resolve(name, ctx.scopes)
        return write_operation(ctx, tool, tool.input_model.model_validate(args))
    spec = {"title": "same name", "expires_at": now_ms() + 90000, "max_account_risk_usd": "400",
            "steps": [{"id": "entry", "intent": intent()}]}
    draft = call("trading_save_plan", account_id=live, expected_version=0, idempotency_key="draft-live", spec=spec)
    plan = dict(account_id=live, plan_id=draft["id"], version=1)
    command = dict(**plan, step_id="entry", idempotency_key="same-step")
    with pytest.raises(CapabilityError, match="disabled"):
        call("trading_submit_command", **command)
    def switch(enabled, key):
        return client.post("/api/trading/execution", json=dict(account_id=live, enabled=enabled,
                           environment="live", idempotency_key=key), headers=headers)
    assert switch(True, "on").json()["enabled"]
    approve = dict(**plan, digest=draft["digest"], idempotency_key="approve")
    assert client.post("/api/trading/approve", json=approve, headers=headers).status_code == 200
    with pytest.raises(CapabilityError, match="Unknown plan"):
        call("trading_submit_command", **{**command, "account_id": demo})
    submitted = call("trading_submit_command", **command)
    assert submitted["account_id"] == live
    assert call("trading_submit_command", **command)["id"] == submitted["id"]
    assert not switch(False, "off").json()["enabled"]
    assert switch(True, "again").json()["enabled"]
    with database.begin() as db:
        assert db.get(m.Account, demo).enabled
        assert db.get(m.Command, submitted["id"]).state == "rejected"
        assert db.get(m.Plan, plan["plan_id"]).state == "stopped"
        items = discover.handler(ctx, discover.input_model(), db)["items"]
        assert {r["id"] for r in items} == {live, demo}


def test_monthly_performance_is_read_only_and_account_scoped(trading_client):
    client, aid = trading_client
    assert client.get("/api/trading/equity/monthly",params={"account_id":aid}).status_code==401
    client.cookies.set("session","browser")
    result=client.get("/api/trading/equity/monthly",params={"account_id":aid,"year":2025})
    assert result.status_code==200
    assert len(result.json()["months"])==12
    assert client.get("/api/trading/equity/monthly",params={"account_id":"ungranted"}).status_code in (403,404)
    assert client.get("/api/trading/equity/monthly/orders",params={"account_id":aid,"year":2025,"month":13}).status_code==422
    ctx=CallContext("test-assistant",digest("assistant"),frozenset({"trading:read"}),"test",time.monotonic()+60)
    registry=build_registry()
    for name,args in [("trading_monthly_pnl",{"year":2025}),("trading_monthly_orders",{"year":2025,"month":1})]:
        tool=registry.resolve(name,ctx.scopes)
        assert tool.effect=="read"
        assert tool.handler(ctx,tool.input_model(account_id=aid,**args))
        with pytest.raises(CapabilityError):
            tool.handler(ctx,tool.input_model(account_id="ungranted",**args))


@pytest.mark.parametrize("environment", ["demo", "live"])
def test_connected_account_history_is_scoped_to_its_read_grant(trading_client, database, environment):
    client, aid = trading_client
    with database.begin() as db:
        account = db.get(m.Account, aid)
        account.identity = {**account.identity, "environment": environment}
        account.enabled = False
        db.get(m.Grant, ("mobile-session", aid)).write = False
        _, evidence = Writer(db, aid).add("bridge", "closed", {
            "ticket": "123", "kind": "closed", "symbol": "EURUSD", "opened": "2020-01-01 09:00:00",
            "ended": "2020-01-02 09:00:00", "profit": "10", "commission": "0", "swap": "0",
        })
        db.add(evidence)
    client.cookies.set("session", "browser")
    params = {"account_id": aid, "group": "closed"}
    orders = client.get("/api/trading/archive/orders", params=params)
    assert orders.status_code == 200, orders.text
    assert [item["account_id"] for item in orders.json()["items"]] == [aid]
    assert client.get("/api/trading/archive/symbols", params=params).json()["items"] == ["EURUSD"]
    assert client.get("/api/trading/archive/pnl", params=params).json()["total"] == "10.0000000000"
    assert client.get("/api/trading/archive/orders", params={**params, "account_ids": aid}).status_code == 403
    with database.begin() as db:
        db.delete(db.get(m.Grant, ("mobile-session", aid)))
    assert client.get("/api/trading/archive/orders", params=params).status_code == 403


def test_combined_archive_routes_authorize_each_account_and_aggregate(trading_client, database):
    client, first_id = trading_client
    with database.begin() as db:
        first = db.get(m.Account, first_id)
        first.identity = {"environment":"archived", "login":"123456", "broker":"NORD",
                          "server":"NORD", "currency":"USD"}
        second = m.Account(id="archive-oanda", identity={"environment":"archived", "login":"654321",
            "broker":"OANDA", "server":"OANDA", "currency":"USD"}, token_hash="archive-token",
            enabled=False, snapshot={"orders":[]})
        db.add(second)
        db.flush()
        db.add(m.Grant(agent_id="mobile-session", account_id=second.id, write=False))
        for account, ticket, value, locator in ((first, "1", "10", "first"),
                                                 (second, "2", "5", "second")):
            row, evidence = Writer(db, account.id).add("bridge", locator, {
                "ticket":ticket, "kind":"closed", "symbol":"EURUSD", "opened":"2020-01-01 09:00:00",
                "ended":"2020-01-02 09:00:00", "profit":value, "commission":"0", "swap":"0"})
            db.add(evidence)
        second_id = second.id
    client.cookies.set("session", "browser")
    scope = [("account_id", first_id), ("account_ids", first_id), ("account_ids", second_id)]
    response = client.get("/api/trading/archive/orders", params=scope)
    assert response.status_code == 200, response.text
    assert {item["account_source"]["broker"] for item in response.json()["items"]} == {"NORD", "OANDA"}
    pnl_result = client.get("/api/trading/archive/pnl", params=scope + [("group", "closed")])
    assert pnl_result.status_code == 200 and pnl_result.json()["total"] == "15.0000000000"
    symbols = client.get("/api/trading/archive/symbols", params=scope + [("group", "closed")])
    assert symbols.status_code == 200 and symbols.json()["items"] == ["EURUSD"]
    curve = client.get("/api/trading/equity/history", params=scope + [
        ("period", "30"), ("year", "2020"), ("granularity", "day")])
    assert curve.status_code == 200, curve.text
    assert curve.json()["items"][-1]["realized_pl"] == "15"
    monthly_result = client.get("/api/trading/equity/monthly", params=scope + [("year", "2020")])
    assert monthly_result.status_code == 200, monthly_result.text
    assert monthly_result.json()["months"][0]["realized"] == "15.0000000000"
    month_orders = client.get("/api/trading/equity/monthly/orders", params=scope + [
        ("year", "2020"), ("month", "1"), ("mode", "realized")])
    assert month_orders.status_code == 200 and len(month_orders.json()["items"]) == 2
    denied = client.get("/api/trading/archive/orders", params=scope + [("account_ids", "not-granted")])
    assert denied.status_code in (403, 404)


def test_apply_revision_requires_session_csrf_and_write_grant(trading_client, database, tmp_path):
    from test_trading_revisions import open_once

    from adapters.mt4.agent.mock import MockTerminal

    client, aid = trading_client
    terminal = MockTerminal(tmp_path / "revisions.db", snapshot().model_dump())
    request = open_once(database, aid, terminal)
    terminal.close()
    body = request.model_dump()
    url = f"/api/trading/plans/{request.plan_id}/apply"
    assert client.post(url, json=body).status_code == 401
    client.cookies.set("session", "browser")
    assert client.post(url, json=body).status_code == 403
    headers = {"X-CSRF-Token": "csrf"}
    assert client.post(url, json={**body, "plan_id": "other"}, headers=headers).status_code == 422
    response = client.post(url, json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["approved_version"] == 2
    assert client.post(url, json=body, headers=headers).json() == response.json()
    with database.begin() as db:
        db.delete(db.get(m.Grant, ("mobile-session", aid)))
    assert client.post(url, json=body, headers=headers).status_code == 403
    with pytest.raises(CapabilityError):
        build_registry().resolve("trading_apply_plan", frozenset({"trading:read", "trading:write"}))


def test_mcp_batch_proposal_session_review_retry_and_revocation(trading_client, database):
    from sqlalchemy import select
    from test_trading_handoff import external_order, external_spec, transfer_spec

    client, aid = trading_client
    client.cookies.set("session", "browser")
    headers = {"X-CSRF-Token": "csrf"}
    ctx = CallContext("test-assistant", digest("assistant"), frozenset({"trading:read", "trading:write"}),
                      "test", time.monotonic() + 60)
    registry = build_registry()
    save = registry.resolve("trading_save_plan", ctx.scopes)
    orders = [external_order("10"), external_order("11")]
    with database.begin() as db:
        acct = db.get(m.Account, aid)
        acct.snapshot = {**acct.snapshot, "orders":orders}
    available = client.get("/api/trading/positions", params={"account_id":aid, "available":True}).json()
    assert [p["ticket"] for p in available["items"]] == ["10", "11"]

    def approve(body, key):
        query = save.input_model.model_validate(dict(account_id=aid, expected_version=0, spec=body,
                                                    idempotency_key="draft"+key))
        plan = write_operation(ctx, save, query)
        q = dict(account_id=aid, plan_id=plan["id"])
        preview = registry.resolve("trading_preview_plan", ctx.scopes)
        review = client.post("/api/trading/preview", json=q, headers=headers).json()
        assert not review["issues"], review
        assert preview.handler(ctx, preview.input_model.model_validate(q))["review_digest"] == review["review_digest"]
        confirm = dict(q, version=1, approved_version=0, digest=plan["digest"], review_digest=review["review_digest"],
                       idempotency_key="confirm"+key)
        path = "/api/trading/plans/"+plan["id"]+"/apply"
        with pytest.raises(CapabilityError):
            registry.resolve("trading_apply_plan", ctx.scopes)
        assert client.post(path, json=confirm).status_code == 403
        response = client.post(path, json=confirm, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "active"
        assert client.post(path, json=confirm, headers=headers).json() == response.json()
        return path, confirm

    _, source = approve(external_spec(orders), "adopt")
    initial = client.get("/api/trading/positions", params={"account_id":aid, "plan_id":source["plan_id"]}).json()
    assert initial["total"] == 2
    path, target = approve(transfer_spec(initial["items"][0]), "move")
    after = client.get("/api/trading/positions", params={"account_id":aid}).json()
    assert {i["manager_plan_id"] for i in after["items"]} == {source["plan_id"],target["plan_id"]}
    with pytest.raises(CapabilityError):
        registry.resolve("trading_submit_command", frozenset({"trading:read"}))
    submit = registry.resolve("trading_submit_command", ctx.scopes)
    for i in range(2):
        query = submit.input_model.model_validate(dict(account_id=aid, plan_id=source["plan_id"], version=1,
            step_id=f"guardp{i}", idempotency_key=f"cannot-run-{i}"))
        with pytest.raises(CapabilityError) as blocked:
            write_operation(ctx, submit, query)
        assert blocked.value.code == "CONDITION_REQUIRED"
    tool = registry.resolve("trading_list_positions", ctx.scopes)
    pages = [tool.handler(ctx, tool.input_model.model_validate(dict(account_id=aid, cursor=i, limit=1)))
             for i in range(2)]
    assert [page["next_cursor"] for page in pages] == [1, None]
    assert [page["items"][0] for page in pages] == after["items"]
    with database.begin() as db:
        assert not db.scalar(select(m.Command))
        db.delete(db.get(m.Grant, ("mobile-session", aid)))
    assert client.post(path, json=target, headers=headers).status_code == 403


def test_release_with_unchanged_sl_then_readopt_without_restoring_old_plan(trading_client, database):
    from alerts.trading import service
    from sqlalchemy import select
    from test_trading_handoff import external_order, external_spec, prepare
    from test_trading_revisions import steps

    client, aid = trading_client
    client.cookies.set("session", "browser")
    headers = {"X-CSRF-Token": "csrf"}
    order = external_order("20")
    with database.begin() as db:
        acct = service.account(db, aid)
        acct.snapshot = {**acct.snapshot, "orders":[order]}
        q = prepare(db, acct, external_spec([order]))
        service.apply_plan(db, acct, q)
        pid = db.scalar(select(m.Position.id))
    path = "/api/trading/plans/"+q.plan_id+"/release"
    request = dict(account_id=aid, plan_id=q.plan_id)
    response = client.post(path+"/preview", json=request, headers=headers)
    assert response.status_code == 200, response.text
    check = response.json()
    assert check["items"][0]["sl"] == order["sl"]
    assert check["items"][0]["rules"][0]["module"] == "protection"
    payload = dict(request, version=1, digest=q.digest, review_digest=check["review_digest"], idempotency_key="release")
    assert client.post(path, json=payload).status_code == 403
    with database.begin() as db:
        acct = service.account(db, aid)
        acct.snapshot = {**acct.snapshot, "orders":[dict(order, lots="0.05")]}
    assert client.post(path, json=payload, headers=headers).status_code == 409
    with database.begin() as db:
        acct = service.account(db, aid)
        assert db.scalar(select(m.Assignment)).ended_at is None
        acct.snapshot = {**acct.snapshot, "orders":[order]}
    result = client.post(path, json=payload, headers=headers)
    assert result.status_code == 200 and result.json()["state"] == "released"
    assert client.post(path, json=payload, headers=headers).json() == result.json()
    assert client.post("/api/trading/control", json=dict(request, version=1, control="activate",
        idempotency_key="restore"), headers=headers).status_code == 409
    available = client.get("/api/trading/positions", params=dict(account_id=aid, available=True)).json()
    assert available["items"][0]["position_id"] == pid
    with database.begin() as db:
        acct = service.account(db, aid)
        body = external_spec([order])
        del body["external"]
        body["positions"] = {"p0":pid}
        body["steps"][0]["condition"] = steps()[1]["condition"]
        new = prepare(db, acct, body)
        service.apply_plan(db, acct, new)
        new_owner = db.scalar(select(m.Assignment).where(m.Assignment.ended_at.is_(None)))
        assert (new_owner.generation, new_owner.plan_id) == (2, new.plan_id)
        assert acct.snapshot["orders"] == [order]
        assert not db.scalar(select(m.Command))


def test_offline_entry_approval_requires_csrf_and_never_enqueues(trading_client, database):
    from test_trading_entry_modes import pending_spec

    client, aid = trading_client
    client.cookies.set("session", "browser")
    headers = {"X-CSRF-Token": "csrf"}
    with database.begin() as db:
        acct = db.get(m.Account, aid)
        acct.snapshot = {**acct.snapshot, "ea_online": False, "quotes": {}}
    draft = client.post("/api/trading/plans", headers=headers, json={
        "account_id": aid, "expected_version": 0, "idempotency_key": "offline-draft", "spec": pending_spec(),
    }).json()
    query = {"account_id": aid, "plan_id": draft["id"]}
    assert not client.post("/api/trading/preview-entry", headers=headers, json=query).json()["issues"]
    confirm = {**query, "version": draft["version"], "digest": draft["digest"], "idempotency_key": "offline-approval"}
    assert client.post("/api/trading/approve-entry", json=confirm).status_code == 403
    assert client.post("/api/trading/approve-entry", headers=headers, json=confirm).json()["state"] == "approved"
    started = client.post("/api/trading/control", headers=headers, json={
        **query, "version": draft["version"], "control": "activate", "idempotency_key": "offline-activation",
    }).json()
    assert started["state"] == "active" and started["entry_preparation"]["started_at"]
    assert started["commands"] == []
    submit = client.post("/api/trading/commands", headers=headers, json={
        **query, "version": draft["version"], "step_id": "entry", "idempotency_key": "bypass-worker",
    })
    assert submit.status_code == 409 and submit.json()["detail"]["code"] == "CONDITION_REQUIRED"


@pytest.mark.parametrize("window",[None,30])
def test_shared_portion_http_and_mcp_agree(trading_client, database, monkeypatch,window):
    from alerts import history_retention
    from alerts.trading import management, market_basis, service
    from test_trading_managed_exit import action, install, position, quote

    client, aid = trading_client
    client.cookies.set("session", "browser")
    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    steps = [dict(id=f"exit{i}", module="exit", portions=3, trigger="p0", targets=["p0"], defensive=i==2 or None, exit_window_seconds=window,
                  exit_scope="selected_positions", condition=dict(kind="at_or_above",source="mt4_r_v1",threshold=str(i)),
                  intent=action("p0",action="close")) for i in range(2,7)]
    with database.begin() as db:
        acct = service.account(db, aid)
        _, query = install(db,acct,[position("10","0.30")],steps)
        from alerts.trading.schemas import PlanSpec
        from alerts.trading.templates import recipe, verify_instance
        spec = PlanSpec.model_validate(db.get(m.Revision,(query.plan_id,1)).spec)
        saved = recipe(spec, ["protection"])
        rule, = saved["steps"]
        assert rule["defensive"] and rule["portions"] == 3
        assert "position_id" not in rule and "portion" not in rule and "rule_id" not in rule
        verify_instance(saved,[spec.steps[0].model_copy(update={"rule_id":None})])
        quote(acct,"1.0907")
        management.tick(db,acct)
    ctx = CallContext("test-assistant", digest("assistant"), frozenset({"trading:read"}),
                      "test", time.monotonic()+60)
    get = build_registry().resolve("trading_get_plan",ctx.scopes)
    mcp = get.handler(ctx,get.input_model(account_id=aid, plan_id=query.plan_id))
    http = client.get(f"/api/trading/plans/{query.plan_id}", params={"account_id":aid})
    assert http.status_code == 200
    rules = http.json()["rules"]
    assert rules == mcp["rules"]
    if window:
        assert rules[0]["exit_window_seconds"]==30
        assert rules[0]["exit_signal"]["execution_deadline"]==rules[0]["exit_signal"]["observed_at"]+30000
        change={"account_id":aid,"expected_version":1,"plan_id":query.plan_id,
                "idempotency_key":"legacy-override","spec":spec.model_dump(mode="json",exclude_unset=True)}
        rejected=client.post("/api/trading/plans",json=change,headers={"X-CSRF-Token":"csrf","X-OMS-Entry":"2"})
        assert rejected.status_code==409 and rejected.json()["detail"]["code"]=="CLIENT_UPDATE_REQUIRED"
        with pytest.raises(CapabilityError):
            build_registry().resolve("trading_portion_retry",ctx.scopes)
    summary = http.json()["allocation"]
    assert summary == mcp["allocation"]
    assert summary["completed"] == 0 and summary["reserved"] == 2
    assert float(summary["confirmed"]) == 0 and float(summary["pending"]) == .1
    assert rules[0]["defensive"] and rules[0]["portion"]["number"] == 1
    assert rules[1]["state"] == "queued" and rules[1]["portion"]["number"] == 2


def test_scale_http_and_agent_read_only(trading_client,database,monkeypatch):
    from alerts.trading import market_basis, scale_review
    from sqlalchemy import select
    from test_trading_scale import bar, step
    client,aid=trading_client
    client.cookies.set("session","browser")
    monkeypatch.setattr(market_basis,"sources",lambda *a:{"EURUSD":dict(
        composite_id="mt4-btc:test",revision_id="rev",calendar="utc0")})
    monkeypatch.setattr(scale_review,"sample",lambda *a:dict(atr14="0.002",reference_end=60000,reference_bar=bar()))
    q=dict(account_id=aid,step=step(),entry="1.1",lots="0.1",sl="1.1",distance="0.003",
           max_account_risk_usd="400",group_budget_usd="180",max_adds=5)
    headers={"X-CSRF-Token":"csrf","X-OMS-Entry":"2","X-OMS-Exit":"2"}
    response=client.post("/api/trading/scale/estimate",json=q,headers=headers)
    assert response.status_code==200,response.text
    ctx=CallContext("test-assistant",digest("assistant"),frozenset({"trading:read"}),"test",time.monotonic()+60)
    cap=build_registry().resolve("trading_estimate_scale",ctx.scopes)
    assert response.json()==cap.handler(ctx,cap.input_model.model_validate(q))
    formula=step()
    formula.pop("trigger")
    draft=dict(account_id=aid,expected_version=0,idempotency_key="scale-demo",spec=dict(
        schema_version=2,title="scale",steps=[],pending_scale=formula,max_account_risk_usd="400",
        group_budget_usd="180",max_adds=5,expires_at=now_ms()+900000,add_deadline=now_ms()+450000))
    r=client.post("/api/trading/plans",json=draft,headers=headers)
    assert r.status_code==409 and "CLIENT_UPDATE_REQUIRED" in r.text
    r=client.post("/api/trading/plans",json=draft,headers={**headers,"X-OMS-Scale":"1"})
    assert r.status_code==200,r.text
    with database.begin() as db:
        assert not db.scalar(select(m.Command.id))
        assert not db.scalar(select(m.RuleRun.id))


def test_stop_preview_read_only_parity(trading_client, monkeypatch, database):
    from types import SimpleNamespace

    from alerts.trading import candle_stop
    from sqlalchemy import select

    client, aid = trading_client
    client.cookies.set("session", "browser")
    monkeypatch.setattr(candle_stop, "binding", lambda *a: SimpleNamespace(revision_id="source"))
    monkeypatch.setattr(candle_stop, "display_stop", lambda *a: dict(sl="1.07152", historical=True))
    query = dict(account_id=aid, symbol="EURUSD", side="sell", revision_id="source",
                 initial_stop_v1=dict(kind="candle", timeframe="H4", shift=0, atr_period=14, atr_multiple="0.3"),
                 sizing=dict(price="1.06700", lots="0.01", max_loss_usd="10", max_account_risk_usd="50",
                             max_deviation="0.00020", market=False, dynamic=True, rule_version="v1"))
    response = client.post("/api/trading/entry-stop", json=query, headers={"X-CSRF-Token":"csrf"})
    assert response.status_code == 200
    ctx = CallContext("test-assistant", digest("assistant"), frozenset({"trading:read"}),
                      "test", time.monotonic() + 60)
    tool = build_registry().resolve("trading_preview_entry_stop", ctx.scopes)
    assert tool.handler(ctx, tool.input_model.model_validate(query)) == response.json()
    assert response.json()["budget"]["lots"] == "0.01"
    with database.begin() as db:
        assert not db.scalar(select(m.Command)) and not db.scalar(select(m.Plan))
