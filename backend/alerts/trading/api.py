"""Session/CSRF protected browser routes and a separately authenticated WSS bridge."""

import asyncio
import json
import time
from types import SimpleNamespace

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from pydantic import ValidationError
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState

from ..capabilities.context import CapabilityError
from ..storage import now_ms, transaction
from . import archive_query, bridge, equity, monthly, plan_history, positions, service, templates
from . import models as m
from . import schemas as s
from .domain import FRESH_MS


def invoke(operation):
    try:
        with transaction() as db:
            return operation(db)
    except CapabilityError as error:
        raise HTTPException(409 if error.code not in {"FORBIDDEN", "NOT_FOUND"} else
                            (403 if error.code == "FORBIDDEN" else 404), error.result()) from None


def compatible_entry(ctx, operation):
    """Validate inside idempotency so old completed requests remain replayable."""
    from functools import wraps

    from .domain import fail

    @wraps(operation)
    def checked(db, acct, q):
        if not ctx.entry_v2 or not getattr(ctx,"exit_v2",False) or not getattr(ctx,"scale_v1",False) or not getattr(ctx,"workflow",False):
            specs = []
            if getattr(q, "spec", None):
                specs.append(q.spec.model_dump())
            if q.plan_id:
                plan = service.plan(db, acct, q.plan_id)
                for version in {plan.version, plan.approved_version} - {None}:
                    specs.append(db.get(m.Revision, (plan.id, version)).spec)
            if not getattr(ctx,"workflow",False) and q.plan_id and db.get(m.PlanControl,q.plan_id):
                fail("CLIENT_UPDATE_REQUIRED","请更新应用后再操作此值守计划")
            if not getattr(ctx,"workflow",False) and any(spec.get("management_end")=="until_flat" for spec in specs):
                fail("CLIENT_UPDATE_REQUIRED","请更新应用后再操作持续管理计划")
            if not getattr(ctx,"scale_v1",False) and any(spec.get("pending_scale") or any(
                    (s.get("condition") or {}).get("scale") for s in spec["steps"]) for spec in specs):
                fail("CLIENT_UPDATE_REQUIRED","请更新应用后再操作此加仓规则")
            if not getattr(ctx,"exit_v2",False) and any(
                    step.get("exit_window_seconds") or step.get("group_key")
                    for spec in specs for step in [*spec["steps"], *((spec.get("management_rules") or {}).get("rules") or [])]):
                fail("CLIENT_UPDATE_REQUIRED","请更新应用后再操作此平仓规则")
            if not ctx.entry_v2 and any((step.get("condition") or {}).get("signal") or
                   step["intent"].get("entry_policy") == "candle_capture_v2"
                   for spec in specs for step in spec["steps"]):
                fail("CLIENT_UPDATE_REQUIRED", "请更新应用后再操作此入场规则")
        return operation(db, acct, q)
    return checked


def router(authenticated):
    def mobile_context(request: Request, _csrf=Depends(authenticated)):
        # The personal app has one authenticated subject; its explicit Grant is
        # still required per bound demo account and is created by the operator CLI.
        return SimpleNamespace(agent_id="mobile-session", session=_csrf, workflow=request.headers.get("X-OMS-Workflow") == "1",
                               entry_v2=request.headers.get("X-OMS-Entry") == "2",
                               exit_v2=request.headers.get("X-OMS-Exit") == "2",
                               scale_v1=request.headers.get("X-OMS-Scale") == "1")

    routes = APIRouter(prefix="/api/trading", dependencies=[Depends(authenticated)])

    @routes.get("/accounts/summary")
    def summary(response: Response, ctx=Depends(mobile_context)):
        response.headers["Cache-Control"] = "private, no-store"
        return invoke(lambda db: {"items": service.projections(db, ctx)})

    @routes.get("/overview")
    def overview(account_id: str, response: Response, ctx=Depends(mobile_context)):
        response.headers["Cache-Control"] = "private, no-store"
        def read(db):
            from .workflow import page
            data = service.projections(db, ctx, account_id)[0]
            if ctx.workflow:
                data["page"] = page(db, service.review_account(db, account_id, ctx))["page"]
            return data
        return invoke(read)

    @routes.get("/accounts")
    def accounts(response: Response, ctx=Depends(mobile_context)):
        response.headers["Cache-Control"] = "private, no-store"
        return invoke(lambda db: {"items": [
            {**service.state(db, a), "display_login": a.identity["login"]}
            for a in service.visible_accounts(db, ctx)
        ]})

    @routes.get("/archive/orders")
    def archive_orders(q: s.ArchiveQuery = Depends(), account_ids: list[str] = Query(default=[]), ctx=Depends(mobile_context)):
        return invoke(lambda db: archive_query.orders(db, service.review_history_accounts(db,q.account_id,account_ids,ctx),q))

    @routes.get("/archive/pnl")
    def archive_pnl(daily: bool = False, q: s.ArchiveQuery = Depends(), account_ids: list[str] = Query(default=[]), ctx=Depends(mobile_context)):
        return invoke(lambda db: archive_query.pnl(db, service.review_history_accounts(db,q.account_id,account_ids,ctx),q,daily=daily))

    @routes.get("/archive/symbols")
    def archive_symbols(q: s.ArchiveQuery = Depends(), account_ids: list[str] = Query(default=[]), ctx=Depends(mobile_context)):
        return invoke(lambda db: archive_query.symbols(db, service.review_history_accounts(db,q.account_id,account_ids,ctx),q))

    @routes.get("/archive/detail")
    def archive_detail(q: s.ArchiveDetail = Depends(), ctx=Depends(mobile_context)):
        return invoke(lambda db: archive_query.detail(db, service.review_account(db,q.account_id,ctx),q))

    @routes.post("/scale/estimate")
    def estimate_scale(q: s.ScaleEstimate, ctx=Depends(mobile_context)):
        from .scale_review import estimate

        return invoke(lambda db: estimate(db, service.review_account(db, q.account_id, ctx), q))

    @routes.get("/positions")
    def positions_view(q: s.PositionQuery = Depends(), ctx=Depends(mobile_context)):
        return invoke(lambda db: positions.list_positions(db, service.review_account(db, q.account_id, ctx), q))

    @routes.get("/groups/{group_id}")
    def group_view(group_id: str, account_id: str, ctx=Depends(mobile_context)):
        q = s.GroupQuery(account_id=account_id, group_id=group_id)
        return invoke(lambda db: positions.get_group(db, service.review_account(db, account_id, ctx), q))

    @routes.get("/history/plans")
    def plan_history_view(response: Response, q: s.PlanHistoryQuery = Depends(), ctx=Depends(mobile_context)):
        response.headers["Cache-Control"] = "private, no-store"
        return invoke(lambda db: plan_history.history(db, service.review_account(db, q.account_id, ctx), q))

    @routes.post("/execution")
    def execution(q: s.ExecutionSwitch, ctx=Depends(mobile_context)):
        return invoke(lambda db: service.idempotent(db, service.account(
            db, q.account_id, ctx, write=True, allow_unknown=not q.enabled), q, service.set_execution))

    @routes.get("/equity/monthly")
    def monthly_history(q: s.MonthlyQuery = Depends(), account_ids: list[str] = Query(default=[]), ctx=Depends(mobile_context)):
        return invoke(lambda db: monthly.archived_history(db, service.review_archive_accounts(db,q.account_id,account_ids,ctx),q)
            if account_ids else monthly.history(db, service.review_account(db,q.account_id,ctx),q))

    @routes.get("/equity/monthly/orders")
    def monthly_orders(q: s.MonthlyOrdersQuery = Depends(), account_ids: list[str] = Query(default=[]), ctx=Depends(mobile_context)):
        return invoke(lambda db: monthly.archived_orders(db,service.review_archive_accounts(db,q.account_id,account_ids,ctx),q)
            if account_ids else monthly.orders(db, service.review_account(db, q.account_id, ctx), q))

    @routes.get("/equity/history")
    def equity_history(q: s.EquityHistoryQuery = Depends(), account_ids: list[str] = Query(default=[]), ctx=Depends(mobile_context)):
        return invoke(lambda db: archive_query.realized_history(db, service.review_archive_accounts(db,q.account_id,account_ids,ctx),q)
            if account_ids else equity.history(db, service.review_account(db,q.account_id,ctx),q))

    @routes.post("/equity/reference")
    def equity_reference(q: s.EquityReference, ctx=Depends(mobile_context)):
        return invoke(lambda db: service.idempotent(db, service.account(db, q.account_id, ctx, write=True), q, equity.set_year))

    @routes.post("/equity/resume")
    def equity_resume(q: s.ResumeEquity, ctx=Depends(mobile_context)):
        return invoke(lambda db: service.idempotent(db, service.account(db, q.account_id, ctx, write=True), q, equity.resume))

    @routes.get("/state")
    def state(q: s.StateQuery = Depends(), ctx=Depends(mobile_context)):
        def read(db):
            if ctx.workflow and db.bind.dialect.name == "postgresql":
                db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            return service.state(db, service.review_account(db,q.account_id,ctx),q,workflow_view=ctx.workflow)
        return invoke(read)

    @routes.get("/plans/summary")
    def summary_page(account_id: str, cursor: str | None = None, group: str | None = None,
                     limit: int = Query(20, ge=1, le=100), ctx=Depends(mobile_context)):
        from .workflow import page

        def read(db):
            if db.bind.dialect.name == "postgresql":
                db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            return page(db, service.review_account(db, account_id, ctx), cursor=cursor, group=group, limit=limit)
        return invoke(read)

    @routes.get("/plans")
    def plan_page(q: s.StateQuery = Depends(), ctx=Depends(mobile_context)):
        def read(db):
            acct = service.review_account(db, q.account_id, ctx)
            return {"account_id": acct.id, **service.plan_page(db, acct, q.plan_offset)}

        return invoke(read)

    @routes.get("/templates")
    def templates_view(response: Response, q: s.TemplateQuery = Depends(), ctx=Depends(mobile_context)):
        response.headers["Cache-Control"] = "private, no-store"
        return invoke(lambda db: templates.list_templates(db,service.review_account(db,q.account_id,ctx),q))

    @routes.post("/templates")
    def templates_save(q: s.SaveTemplate, ctx=Depends(mobile_context)):
        return invoke(lambda db: templates.save_template(db,service.account_unlocked(
            db,q.account_id,ctx,write=True),q,ctx.agent_id))

    @routes.post("/plans")
    def save(q: s.SavePlan, ctx=Depends(mobile_context)):
        from .entry_preparation import mode

        def write(db):
            unlocked = service.account_unlocked(db, q.account_id, ctx, write=True, allow_unknown=True)
            replay = db.get(m.Request, (unlocked.id, q.idempotency_key))
            if replay or service.is_unapproved_draft(db, unlocked, q.plan_id, q.spec):
                operation = service.save_draft_plan if q.plan_id else service.save_plan
                return tracked(ctx, db, unlocked, q, compatible_entry(ctx, operation), operation_name="save_plan")
            locked = service.account(db, q.account_id, ctx, write=True,
                                     allow_unknown=bool(mode(q.spec)))
            return tracked(ctx, db, locked, q, compatible_entry(ctx, service.save_plan))

        return invoke(write)

    @routes.get("/direct-open")
    def direct_open_state(response: Response, q: s.AccountQuery = Depends(),
                          request_key: s.Identifier | None = None,
                          quote_observed_at: int | None = Query(default=None, gt=0), ctx=Depends(mobile_context)):
        response.headers["Cache-Control"] = "private, no-store"

        def read(db):
            expired = bool(request_key and quote_observed_at and now_ms() - quote_observed_at >= FRESH_MS)
            # Once the frozen quote expires, serialize the lookup with submissions.
            # A delayed POST with this quote can no longer enqueue a command.
            acct = (service.account(db, q.account_id, ctx) if expired else
                    service.review_account(db, q.account_id, ctx))
            return service.direct_open_state(db, acct, request_key, quote_expired=expired)

        return invoke(read)

    @routes.post("/direct-open")
    def direct_open(q: s.DirectOpen, ctx=Depends(mobile_context)):
        return invoke(lambda db: service.idempotent(db, service.account(
            db, q.account_id, ctx, write=True, allow_unknown=True), q, service.direct_open))

    @routes.get("/plans/{plan_id}")
    def get_plan(plan_id: str, account_id: str, ctx=Depends(mobile_context)):
        def read(db):
            acct = service.review_account(db, account_id, ctx)
            return service.plan_view(db, service.plan(db, acct, plan_id))

        return invoke(read)

    @routes.post("/plans/{plan_id}/refresh-entry")
    def refresh_entry(plan_id: str, q: s.RefreshEntry, ctx=Depends(mobile_context)):
        if plan_id != q.plan_id:
            raise HTTPException(status_code=422, detail="Plan ID mismatch")
        from .initial import refresh_entry_quote

        return invoke(lambda db: tracked(ctx, db, service.account(db, q.account_id, ctx, write=True),
                                                    q, refresh_entry_quote))

    @routes.post("/preview")
    def preview(q: s.PlanQuery, ctx=Depends(mobile_context)):
        def read(db):
            acct = service.review_account(db, q.account_id, ctx)
            return service.preview(db, acct, service.plan(db, acct, q.plan_id))

        return invoke(read)

    @routes.post("/preview-entry")
    def preview_entry(q: s.PlanQuery, ctx=Depends(mobile_context)):
        from .workflow_actions import preview

        def run(db):
            acct = service.review_account(db, q.account_id, ctx)
            return preview(db, acct, service.plan(db, acct, q.plan_id), ctx)

        return invoke(run)

    @routes.post("/plans/{plan_id}/approve-and-start")
    def approve_and_start(plan_id: str, q: s.ApproveAndStart, ctx=Depends(mobile_context)):
        from . import workflow_actions

        if plan_id != q.plan_id:
            raise HTTPException(422,"Plan ID mismatch")

        def run(db):
            acct = service.account(db, q.account_id, ctx, write=True, allow_unknown=True)
            def operation(db, acct, q):
                return workflow_actions.start(db, acct, q, ctx)
            return workflow_actions.invoke(db, acct, q, ctx, compatible_entry(ctx, operation))
        return invoke(run)

    @routes.post("/requests/lookup")
    def lookup(q: s.SavePlan | s.RefreshEntry | s.RetryApproval | s.ApproveAndStart | s.ApplyPlan | s.ReleasePlan | s.ApprovePlan | s.ControlPlan | s.WorkflowControl, ctx=Depends(mobile_context)):
        from .workflow_actions import lookup
        return invoke(lambda db: lookup(db, service.account_unlocked(
            db, q.account_id, ctx, write=True, allow_unknown=True), q, ctx))

    def tracked(ctx, db, acct, q, operation, *, operation_name=None):
        from .workflow_actions import invoke as record_request

        return record_request(db, acct, q, ctx, operation, operation_name or operation.__name__)

    @routes.post("/approve-entry")
    def approve_entry(q: s.ApprovePlan, ctx=Depends(mobile_context)):
        from .entry_preparation import approve

        return invoke(lambda db: tracked(ctx, db, service.account(
            db, q.account_id, ctx, write=True, allow_unknown=True), q, compatible_entry(ctx, approve)))

    @routes.post("/portion-review")
    def portion_review(q: s.RetryReview, ctx=Depends(mobile_context)):
        from .portion_retry import review
        return invoke(lambda db: review(db, service.account(db, q.account_id, ctx, write=True), q))

    @routes.post("/portion-retry")
    def portion_retry(q: s.RetryApproval, ctx=Depends(mobile_context)):
        from .portion_retry import approve_retry
        return invoke(lambda db: tracked(ctx, db, service.account(db, q.account_id, ctx, write=True), q, approve_retry))

    @routes.post("/approve")
    def approve(q: s.ApprovePlan, ctx=Depends(mobile_context)):
        # There is deliberately no MCP equivalent of this session-authenticated operation.
        return invoke(lambda db: tracked(ctx, db, service.account(db, q.account_id, ctx, write=True), q, compatible_entry(ctx, service.approve_plan)))

    @routes.post("/plans/{plan_id}/apply")
    def apply(plan_id: str, q: s.ApplyPlan, ctx=Depends(mobile_context)):
        if plan_id != q.plan_id:
            raise HTTPException(status_code=422, detail="Plan ID mismatch")
        return invoke(lambda db: tracked(ctx, db, service.account(db, q.account_id, ctx, write=True),
                                                    q, compatible_entry(ctx, service.apply_plan)))

    @routes.post("/plans/{plan_id}/release/preview")
    def review_release(plan_id: str, q: s.PlanQuery, ctx=Depends(mobile_context)):
        from .handoff import release_review

        if plan_id != q.plan_id:
            raise HTTPException(status_code=422, detail="Plan ID mismatch")
        return invoke(lambda db: release_review(db, service.review_account(db, q.account_id, ctx), q))

    @routes.post("/plans/{plan_id}/release")
    def release(plan_id: str, q: s.ReleasePlan, ctx=Depends(mobile_context)):
        from .handoff import release_batch

        if plan_id != q.plan_id:
            raise HTTPException(status_code=422, detail="Plan ID mismatch")
        return invoke(lambda db: tracked(ctx, db, service.account(db, q.account_id, ctx, write=True),
                                                    q, release_batch))

    @routes.post("/commands")
    def submit(q: s.SubmitCommand, ctx=Depends(mobile_context)):
        return invoke(lambda db: service.submit_command(db, service.account(db, q.account_id, ctx, write=True), q))

    @routes.get("/commands/{command_id}")
    def command(command_id: str, account_id: str, ctx=Depends(mobile_context)):
        return invoke(lambda db: service.get_command(db, service.review_account(db, account_id, ctx), command_id))

    @routes.post("/control")
    def control(q: s.ControlPlan | s.WorkflowControl, ctx=Depends(mobile_context)):
        if isinstance(q, s.WorkflowControl):
            from .workflow_actions import change
            if not ctx.workflow:
                raise HTTPException(409, "请更新客户端")
            return invoke(lambda db: tracked(ctx, db, service.account(
                db,q.account_id,ctx,write=True,allow_unknown=True),q,change,operation_name="workflow_control"))
        if q.control == "archive":
            def archive(db):
                acct = service.account_unlocked(db, q.account_id, ctx, write=True, allow_unknown=True)
                if db.get(m.Request, (acct.id, q.idempotency_key)):
                    return tracked(ctx, db, acct, q, service.control_plan_archive,
                                              operation_name="control_plan")
                if service.is_database_only_archive(db, acct, q.plan_id, q.version):
                    return tracked(ctx, db, acct, q, service.control_plan_archive,
                                              operation_name="control_plan")
                locked = service.account(db, q.account_id, ctx, write=True, allow_unknown=True)
                return tracked(ctx, db, locked, q, service.control_plan)

            return invoke(archive)
        return invoke(lambda db: tracked(ctx, db, service.account(db, q.account_id, ctx, write=True),
            q, compatible_entry(ctx, service.control_plan) if q.control == "activate" else service.control_plan))

    @routes.get("/events")
    def events(q: s.EventQuery = Depends(), ctx=Depends(mobile_context)):
        return invoke(lambda db: service.list_events(db, service.review_account(db, q.account_id, ctx), q))

    return routes


def bridge_router():
    routes = APIRouter()

    def connect(account_id, token):
        with transaction() as db:
            return bridge.connect(db, service.account(db, account_id), token)

    def receive(account_id, generation, raw):
        if len(raw) > 4_000_000:
            raise ValueError("Bridge frame too large")
        message = json.loads(raw)
        if not isinstance(message, dict):
            raise ValueError("Invalid bridge frame")
        with transaction() as db:
            acct = service.account(db, account_id)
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
            acct = service.account(db, account_id)
            bridge.expire_commands(db, acct)
            outgoing = bridge.dispatch(db, acct, generation)
            uncertain = list(db.scalars(select(m.Command.id).where(m.Command.account_id == account_id,
                                                                  m.Command.state == "unknown")))
        return outgoing, uncertain

    @routes.websocket("/api/trading/bridge/{account_id}")
    async def socket(ws: WebSocket, account_id: str):
        try:
            generation = await run_in_threadpool(connect, account_id, ws.headers.get("x-bridge-token", ""))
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
                    kind = await run_in_threadpool(receive, account_id, generation, incoming.result())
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
