"""Dedicated MT4 WSS application. No browser routes or public API startup tasks."""

import asyncio
import json
import time
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Response, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState

from ..capabilities.context import CapabilityError
from ..config import settings
from ..storage import Preference, transaction
from . import bridge, service
from . import models as m
from . import schemas as s
from .domain import ACTIVE, fail
from .workflow_actions import check_execution_format


def set_owner(db, account_id, *, dedicated):
    """Operational cutover under the same lock as dispatch. Never force a new generation."""
    acct = service.account(db, account_id)
    if acct.identity["environment"] != "demo":
        fail("FORBIDDEN", "Demo only")
    if db.scalar(
        select(m.Command.id)
        .where(m.Command.account_id == account_id, m.Command.state.in_(ACTIVE))
        .limit(1)
    ):
        fail("RECONCILIATION_REQUIRED", "Resolve outstanding commands before switching")
    db.merge(Preference(key="oms.gateway." + account_id, value={"dedicated": dedicated}))
    service.event(db, acct, "bridge_owner_changed", {"dedicated": dedicated})
    db.flush()


def bridge_router(*, dedicated=False):
    def owner(db, account_id):
        if dedicated and account_id not in settings.oms_gateway_accounts:
            fail("FORBIDDEN", "Gateway account not configured")
        acct = service.account(db, account_id)
        choice = db.get(Preference, "oms.gateway." + account_id)
        assigned = bool(
            choice
            and choice.value.get("dedicated") is True
            and acct.identity["environment"] == "demo"
        )
        if assigned != dedicated:
            fail("FORBIDDEN", "Wrong bridge endpoint")
        return acct

    routes = APIRouter()

    def connect(account_id, token):
        with transaction() as db:
            return bridge.connect(db, owner(db, account_id), token)

    def receive(account_id, generation, raw):
        if len(raw) > 4_000_000:
            raise ValueError("Bridge frame too large")
        message = json.loads(raw)
        if not isinstance(message, dict):
            raise ValueError("Invalid bridge frame")
        with transaction() as db:
            acct = owner(db, account_id)
            match message.get("type"):
                case "snapshot":
                    bridge.sync(db, acct, generation, s.Snapshot.model_validate(message["body"]))
                case "receipt":
                    bridge.receipt(db, acct, generation, s.Receipt.model_validate(message["body"]))
                case _:
                    raise ValueError("Unknown bridge frame")
        return message["type"]

    def next_frame(account_id, generation):
        with transaction() as db:
            acct = owner(db, account_id)
            bridge.fence(acct, generation)
            bridge.expire_commands(db, acct)
            outgoing = bridge.dispatch(db, acct, generation)
            uncertain = list(
                db.scalars(
                    select(m.Command.id).where(
                        m.Command.account_id == account_id, m.Command.state == "unknown"
                    )
                )
            )
        return outgoing, uncertain

    @routes.websocket("/api/trading/bridge/{account_id}")
    async def socket(ws: WebSocket, account_id: str):
        try:
            generation = await run_in_threadpool(
                connect, account_id, ws.headers.get("x-bridge-token", "")
            )
        except CapabilityError:
            await ws.close(code=1008)
            return
        await ws.accept()
        await ws.send_json({"type": "hello", "protocol": "mw-mt4-v1", "generation": generation})
        incoming = asyncio.create_task(ws.receive_text())
        next_query = 0.0
        try:
            while True:
                done, _ = await asyncio.wait({incoming}, timeout=0.5)
                if done:
                    kind = await run_in_threadpool(
                        receive, account_id, generation, incoming.result()
                    )
                    await ws.send_json({"type": "ack", "for": kind})
                    incoming = asyncio.create_task(ws.receive_text())
                # The dispatch transaction has committed before any network send.
                outgoing, uncertain = await run_in_threadpool(next_frame, account_id, generation)
                if outgoing:
                    await ws.send_json(outgoing)
                elif uncertain and time.monotonic() >= next_query:
                    await ws.send_json({"type": "query_results", "command_ids": uncertain})
                    next_query = time.monotonic() + 5
        except (WebSocketDisconnect, CapabilityError, ValidationError, ValueError, KeyError):
            if ws.client_state != WebSocketState.DISCONNECTED:
                await ws.close(code=1008)
        finally:
            incoming.cancel()
            await asyncio.gather(incoming, return_exceptions=True)

    return routes


@asynccontextmanager
async def lifespan(app):
    with transaction() as db:
        check_execution_format(db)
        for account_id in settings.oms_gateway_accounts:
            account = db.get(m.Account, account_id)
            if not account or account.identity.get("environment") != "demo":
                raise RuntimeError("Unknown or non-demo gateway binding")
    yield


app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=lifespan)
app.include_router(bridge_router(dedicated=True))


@app.get("/readyz")
def ready(response: Response):
    try:
        with transaction() as db:
            db.execute(select(m.Account.id).limit(1))
        return {"status": "ready"}
    except Exception:
        response.status_code = 503
        return {"status": "not_ready"}
