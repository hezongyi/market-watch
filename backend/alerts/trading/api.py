"""Session/CSRF protected browser routes and a separately authenticated WSS bridge."""

import asyncio
import json
import time

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState
from pydantic import ValidationError
from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import transaction
from . import bridge, service
from . import models as m
from . import schemas as s


def invoke(operation):
    try:
        with transaction() as db:
            return operation(db)
    except CapabilityError as error:
        raise HTTPException(409 if error.code not in {"FORBIDDEN", "NOT_FOUND"} else
                            (403 if error.code == "FORBIDDEN" else 404), error.result()) from None


def router(authenticated):
    routes = APIRouter(prefix="/api/trading", dependencies=[Depends(authenticated)])

    @routes.get("/accounts")
    def accounts():
        return invoke(lambda db: {"items": [service.state(db, a) for a in db.scalars(select(m.Account))]})

    @routes.get("/state")
    def state(account_id: str):
        return invoke(lambda db: service.state(db, service.account(db, account_id)))

    @routes.post("/plans")
    def save(q: s.SavePlan):
        return invoke(lambda db: service.idempotent(db, service.account(db, q.account_id), q, service.save_plan))

    @routes.get("/plans/{plan_id}")
    def get_plan(plan_id: str, account_id: str):
        return invoke(lambda db: service.plan_view(db, service.plan(db, service.account(db, account_id), plan_id)))

    @routes.post("/preview")
    def preview(q: s.PlanQuery):
        return invoke(lambda db: service.preview(db, service.account(db, q.account_id),
                                                service.plan(db, service.account(db, q.account_id), q.plan_id)))

    @routes.post("/approve")
    def approve(q: s.ApprovePlan):
        # There is deliberately no MCP equivalent of this session-authenticated operation.
        return invoke(lambda db: service.idempotent(db, service.account(db, q.account_id), q, service.approve_plan))

    @routes.post("/commands")
    def submit(q: s.SubmitCommand):
        return invoke(lambda db: service.submit_command(db, service.account(db, q.account_id), q))

    @routes.get("/commands/{command_id}")
    def command(command_id: str, account_id: str):
        return invoke(lambda db: service.get_command(db, service.account(db, account_id), command_id))

    @routes.post("/control")
    def control(q: s.ControlPlan):
        return invoke(lambda db: service.idempotent(db, service.account(db, q.account_id), q, service.control_plan))

    @routes.get("/events")
    def events(account_id: str, plan_id: str | None = None, command_id: str | None = None,
               before: str | None = None, limit: int = 50):
        q = s.EventQuery(account_id=account_id, plan_id=plan_id, command_id=command_id, before=before, limit=limit)
        return invoke(lambda db: service.list_events(db, service.account(db, q.account_id), q))

    return routes


def bridge_router():
    routes = APIRouter()

    @routes.websocket("/api/trading/bridge/{account_id}")
    async def socket(ws: WebSocket, account_id: str):
        try:
            with transaction() as db:
                acct = service.account(db, account_id)
                generation = bridge.connect(db, acct, ws.headers.get("x-bridge-token", ""))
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
                    raw = incoming.result()
                    if len(raw) > 4_000_000:
                        raise ValueError("Bridge frame too large")
                    message = json.loads(raw)
                    with transaction() as db:
                        acct = service.account(db, account_id)
                        if message.get("type") == "snapshot":
                            bridge.sync(db, acct, generation, s.Snapshot.model_validate(message["body"]))
                        elif message.get("type") == "receipt":
                            bridge.receipt(db, acct, generation, s.Receipt.model_validate(message["body"]))
                        else:
                            raise ValueError("Unknown bridge frame")
                    await ws.send_json({"type": "ack", "for": message["type"]})
                    incoming = asyncio.create_task(ws.receive_text())
                with transaction() as db:
                    acct = service.account(db, account_id)
                    bridge.expire_commands(db, acct)
                    outgoing = bridge.dispatch(db, acct, generation)
                    uncertain = list(db.scalars(select(m.Command.id).where(m.Command.account_id == account_id,
                                                                          m.Command.state == "unknown")))
                # The dispatch transaction has committed before any network send.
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
