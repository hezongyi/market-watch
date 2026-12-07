"""Explicit real-Demo acceptance; task-owned PostgreSQL schema only. Never a pytest auto-test."""

import hashlib
import json
import os
import secrets
import socket
import time
import uuid
from decimal import Decimal as D
from pathlib import Path

from alerts import storage
from alerts.api import authenticated
from alerts.trading import api, bridge
from alerts.trading import models as m
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

private = Path("/private")
evidence = Path("/evidence")
config = json.loads((private / "fault-run.json").read_text())
root = create_engine(os.environ["TRADING_TEST_POSTGRES_URL"])
assert root.dialect.name == "postgresql" and root.url.database.endswith("_test")
schema = "trading_real_fault_" + uuid.uuid4().hex
with root.begin() as db:
    db.execute(text("CREATE SCHEMA " + schema))
url = root.url.update_query_dict({"options": "-csearch_path=" + schema})
engine = create_engine(url)
storage.Base.metadata.create_all(engine)
storage.Session = sessionmaker(engine, expire_on_commit=False)
channel = socket.socket(socket.AF_UNIX)
channel.connect(str(private / "terminal.sock"))
reader = channel.makefile("r")


def rpc(op, **kw):
    channel.sendall((json.dumps({"op": op, **kw}) + "\n").encode())
    out = json.loads(reader.readline())
    assert out["ok"], out
    return out["result"]


snap = rpc("snapshot")
assert snap["identity"] == config["identity"] and not snap["orders"] and snap["trading_allowed"]
assert snap["identity"]["environment"] == "demo" and snap["identity"]["currency"] == "CHF"
original_history = {x["ticket"] for x in snap["history"]}
token = secrets.token_urlsafe(32)
cookie = secrets.token_urlsafe(32)
csrf = secrets.token_urlsafe(24)
with storage.transaction() as db:
    acct = m.Account(
        identity=snap["identity"],
        token_hash=bridge.digest_token(token),
        enabled=True,
        generation=config["generation"] - 1,
        snapshot=snap,
        observed_at=None,
    )
    db.add(acct)
    db.flush()
    aid = acct.id
    db.add(m.Grant(agent_id="mobile-session", account_id=aid, write=True))
    db.add(
        storage.LoginSession(
            token_hash=hashlib.sha256(cookie.encode()).hexdigest(),
            csrf=csrf,
            expires=storage.now_ms() + 3600000,
        )
    )
app = FastAPI()
app.include_router(api.router(authenticated))
app.include_router(api.bridge_router())
client = TestClient(app)
client.cookies.set("session", cookie)
headers = {"x-csrf-token": csrf}
trace = []
frames = []


def log(stage, **kw):
    item = {"at": storage.now_ms(), "stage": stage, **kw}
    trace.append(item)
    print(json.dumps(item), flush=True)
    (evidence / "real-lost-receipt-trace.json").write_text(
        json.dumps(
            {
                "schema": schema,
                "isolated_database": True,
                "transport": "ASGI websocket + real SSH terminal RPC",
                "trace": trace,
            },
            indent=2,
        )
    )


def post(path, body, expected=200):
    r = client.post("/api/trading/" + path, json={"account_id": aid, **body}, headers=headers)
    assert r.status_code == expected, (r.status_code, r.text)
    return r.json()


def recv(ws, kind):
    while True:
        f = ws.receive_json()
        if f["type"] == kind:
            return f
        assert f["type"] == "ack", f


def sync(ws, seq):
    current = rpc("snapshot")
    current["sequence"] = seq
    ws.send_json({"type": "snapshot", "body": current})
    recv(ws, "ack")
    return current


def result(key):
    end = time.monotonic() + 20
    while time.monotonic() < end:
        r = rpc("query", command_id=key)
        if r and r["state"] != "executing":
            return r
        time.sleep(0.25)
    raise AssertionError("No durable terminal result; do not resend")


log("isolated_schema_created", generation=config["generation"])
with client.websocket_connect(
    "/api/trading/bridge/" + aid, headers={"x-bridge-token": token}
) as ws:
    hello = recv(ws, "hello")
    generation = hello["generation"]
    assert generation == config["generation"]
    rpc("lease", generation=generation)
    snap = sync(ws, 1)
    now = storage.now_ms()
    q = snap["quotes"]["EURUSD"]
    fx = snap["usd_chf_quote"]
    assert all(0 <= now - x["observed_at"] <= 15000 for x in [q, fx])
    rule = next(r for r in snap["instruments"] if r["symbol"] == "EURUSD")
    price = D(q["ask"])
    base = {
        "symbol": "EURUSD",
        "rule_version": rule["version"],
        "max_spread": "0.001",
        "max_deviation": "0.0005",
        "max_loss_usd": "5",
    }
    spec = {
        "title": "Real Demo receipt loss and agent reconnect; one protected entry",
        "expires_at": now + 600000,
        "max_account_risk_usd": "10",
        "notify_ntfy": False,
        "steps": [
            {
                "id": "entry",
                "intent": {
                    **base,
                    "action": "open",
                    "order_type": "buy",
                    "lots": "0.01",
                    "price": str(price),
                    "sl": str(price - D(".002")),
                    "tp": str(price + D(".004")),
                },
            },
            {
                "id": "close",
                "after": "entry",
                "intent": {**base, "action": "close", "position_step": "entry", "lots": "0.01"},
            },
        ],
    }
    p = post("plans", {"idempotency_key": "fault-save", "expected_version": 0, "spec": spec})
    pid = p["id"]
    assert not post("preview", {"plan_id": pid})["issues"]
    post(
        "approve",
        {
            "plan_id": pid,
            "version": p["version"],
            "digest": p["digest"],
            "idempotency_key": "fault-approve",
        },
    )
    # Explicit command flow here tests transport recovery; the other plan tests background management.
    cmd = post(
        "commands",
        {"plan_id": pid, "version": 1, "step_id": "entry", "idempotency_key": "fault-entry"},
    )
    f = recv(ws, "command")
    assert f["command_id"] == cmd["id"]
    frames.append(f)
    handoff = rpc("handoff", frame=f)
    assert handoff["fresh"] and handoff["handoffs_this_process"] == 1
    durable = result(cmd["id"])
    assert durable["state"] == "succeeded" and durable["evidence"]["broker_verified"]
    snap = rpc("snapshot")
    assert len(snap["orders"]) == 1
    ticket = durable["evidence"]["order"]["ticket"]
    assert snap["orders"][0]["ticket"] == ticket
    assert D(snap["orders"][0]["lots"]) == D(".01") and D(snap["orders"][0]["sl"]) == D(
        spec["steps"][0]["intent"]["sl"]
    )
    with storage.transaction() as db:
        assert db.get(m.Command, cmd["id"]).state == "dispatched"
    log(
        "broker_committed_receipt_deliberately_withheld",
        command_id=cmd["id"],
        ticket=ticket,
        protected=True,
        actual_handoffs=1,
    )
    # Exit the real route without sending the receipt.
engine.dispose()
log("websocket_closed_backend_connections_disposed")
reopened = rpc("restart")
assert reopened["process_reopened"]
log(
    "ssh_terminal_agent_process_restarted",
    previous_handoffs=reopened["previous"]["handoffs_this_process"],
)
time.sleep(21)  # Natural busy-fence expiry, no clock/observed_at rewriting.
with client.websocket_connect(
    "/api/trading/bridge/" + aid, headers={"x-bridge-token": token}
) as ws:
    hello = recv(ws, "hello")
    assert hello["generation"] == generation + 1
    generation = hello["generation"]
    rpc("lease", generation=generation)
    query = recv(ws, "query_results")
    assert query["command_ids"] == [cmd["id"]]
    with storage.transaction() as db:
        assert db.get(m.Command, cmd["id"]).state == "unknown"
    blocked = post(
        "commands",
        {"plan_id": pid, "version": 1, "step_id": "entry", "idempotency_key": "fault-entry-retry"},
        expected=409,
    )
    assert blocked["detail"]["code"] == "RESULT_UNKNOWN", blocked
    duplicate = rpc("handoff", frame={**f, "generation": generation})
    assert duplicate == {"fresh": False, "handoffs_this_process": 0}
    snap = sync(ws, 1)
    assert len(snap["orders"]) == 1 and snap["orders"][0]["ticket"] == ticket
    recovered = result(cmd["id"])
    assert recovered["evidence"]["journal_recovered"] and recovered["evidence"]["broker_verified"]
    ws.send_json({"type": "receipt", "body": recovered})
    recv(ws, "ack")
    with storage.transaction() as db:
        assert db.get(m.Command, cmd["id"]).state == "succeeded"
    same = post(
        "commands",
        {"plan_id": pid, "version": 1, "step_id": "entry", "idempotency_key": "fault-entry"},
    )
    assert same["id"] == cmd["id"]
    again = post(
        "commands",
        {
            "plan_id": pid,
            "version": 1,
            "step_id": "entry",
            "idempotency_key": "fault-entry-after-recovery",
        },
    )
    assert again["id"] == cmd["id"]
    log(
        "unknown_recovered_from_same_uuid_without_second_handoff",
        command_id=cmd["id"],
        ticket=ticket,
        unknown_mutation_frozen=True,
        duplicate_handoff=False,
        generation=generation,
    )
    sync(ws, 2)
    close = post(
        "commands",
        {"plan_id": pid, "version": 1, "step_id": "close", "idempotency_key": "fault-close"},
    )
    f2 = recv(ws, "command")
    assert f2["command_id"] == close["id"]
    assert rpc("handoff", frame=f2)["fresh"]
    closed = result(close["id"])
    assert closed["state"] == "succeeded"
    ws.send_json({"type": "receipt", "body": closed})
    recv(ws, "ack")
    snap = sync(ws, 3)
    assert not snap["orders"]
    history = [x for x in snap["history"] if x["ticket"] not in original_history]
    assert len(history) == 1 and history[0]["ticket"] == ticket, history
    out = post(
        "control",
        {"plan_id": pid, "version": 1, "control": "archive", "idempotency_key": "fault-archive"},
    )
    assert out["state"] == "archived"
    with storage.transaction() as db:
        commands = list(db.scalars(select(m.Command).where(m.Command.account_id == aid)))
        assert len(commands) == 2 and all(x.state == "succeeded" for x in commands)
        db.get(m.Account, aid).enabled = False
        db.delete(db.get(storage.LoginSession, hashlib.sha256(cookie.encode()).hexdigest()))
    log(
        "closed_archived_final_broker_history_proves_single_entry",
        plan_id=pid,
        entry_command=cmd["id"],
        close_command=close["id"],
        ticket=ticket,
        commands=2,
        final_orders=0,
        new_closed_tickets=1,
    )
    (evidence / "real-lost-receipt-result.json").write_text(
        json.dumps(
            {
                "schema": schema,
                "plan_id": pid,
                "state": out["state"],
                "commands": [
                    dict(id=x.id, state=x.state, step=x.step_id, payload=x.payload, result=x.result)
                    for x in commands
                ],
                "new_broker_history": history,
                "production_or_dev_fault_injection": False,
            },
            indent=2,
        )
    )
channel.close()
engine.dispose()
root.dispose()
