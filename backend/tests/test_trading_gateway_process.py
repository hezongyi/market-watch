"""Loopback-only WSS acceptance. No API, Web, market runtime or external broker."""

import json
import os
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

from alerts.storage import Preference
from alerts.trading import gateway, models, service
from alerts.trading.domain import digest
from alerts.trading.workflow_actions import MINIMUM_FORMAT_KEY
from test_trading_commands import snapshot
from test_trading_postgres import pg, seed  # noqa: F401


def test_gateway_process(pg, tmp_path):  # noqa: F811
    from websockets.sync.client import connect

    engine, factory = pg
    account_id, query = seed(engine, factory)
    with factory.begin() as db:
        db.merge(Preference(key=MINIMUM_FORMAT_KEY, value={"minimum": 1}))
        gateway.set_owner(db, account_id, dedicated=True)
        db.get(models.Account, account_id).observed_at = 1  # expired synthetic executor
    key, cert = tmp_path / "key.pem", tmp_path / "cert.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-nodes",
            "-newkey",
            "rsa:2048",
            "-days",
            "1",
            "-keyout",
            key,
            "-out",
            cert,
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        stderr=subprocess.DEVNULL,
    )
    ctx = ssl.create_default_context(cafile=str(cert))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        env = dict(
            os.environ,
            PYTHONPATH=str(Path(__file__).resolve().parents[1]),
            ALERTS_DATABASE_URL=engine.url.render_as_string(hide_password=False),
            ALERTS_DATABASE_EXPECTED_VERSION="140024",
            ALERTS_OMS_GATEWAY_ACCOUNTS=json.dumps([account_id]),
        )
        fd = listener.fileno()
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "alerts.trading.gateway:app",
                "--fd",
                str(fd),
                "--ssl-keyfile",
                key,
                "--ssl-certfile",
                cert,
                "--log-level",
                "warning",
            ],
            pass_fds=(fd,),
            cwd=tmp_path,
            env=env,
        )
        try:
            url = f"wss://127.0.0.1:{port}/api/trading/bridge/{account_id}"
            with connect(
                url, ssl=ctx, additional_headers={"X-Bridge-Token": "fixture"}, open_timeout=15
            ) as ws:
                assert json.loads(ws.recv(timeout=5))["generation"] == 2
                timings = []
                for sequence in range(1, 101):
                    sample = snapshot().model_dump()
                    sample["sequence"] = sequence
                    started = time.monotonic()
                    ws.send(json.dumps(dict(type="snapshot", body=sample)))
                    assert json.loads(ws.recv(timeout=5)) == {"type": "ack", "for": "snapshot"}
                    timings.append(time.monotonic() - started)
                print("WSS 100 snapshot ACK p95 ms", round(sorted(timings)[94] * 1000, 2))
                with factory.begin() as db:
                    acct = service.account(db, account_id)
                    assert acct.generation == 2 and acct.sequence == 100
                    cmd = service.submit_command(db, acct, query)
                frame = json.loads(ws.recv(timeout=5))
                assert frame["command_id"] == cmd["id"]
                order = dict(
                    ticket="42",
                    symbol="EURUSD",
                    order_type="buy",
                    lots="0.10",
                    open_price="1.10010",
                    sl="1.09000",
                    tp="1.12000",
                    status="position",
                    broker_time="native",
                )
                receipt = dict(
                    command_id=cmd["id"],
                    state="succeeded",
                    evidence=dict(
                        broker_verified=True, intent_hash=digest(cmd["payload"]), order=order
                    ),
                )
                for _ in range(2):
                    ws.send(json.dumps(dict(type="receipt", body=receipt)))
                    assert json.loads(ws.recv(timeout=5))["for"] == "receipt"
            with factory.begin() as db:
                assert db.get(models.Command, cmd["id"]).state == "succeeded"
                gateway.set_owner(db, account_id, dedicated=False)
        finally:
            proc.terminate()
            proc.wait(timeout=10)
