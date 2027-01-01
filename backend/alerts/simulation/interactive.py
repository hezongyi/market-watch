"""Explicit simulation operations. No forwarding of client paths or broker commands."""

from decimal import Decimal
from types import SimpleNamespace

from ..trading import plan_history, service, workflow_actions
from ..trading import schemas as s
from .advance import advance, target
from .example import ACCOUNT, example
from .runtime import resume


def operation(runtime, action, params):
    ctx = SimpleNamespace(session="isolated", agent_id="mobile-session", workflow=True)
    if action == "quote":
        bid, ask = Decimal(params["bid"]), Decimal(params["ask"])
        if not (
            0 < bid <= ask < 100 and bid.as_tuple().exponent >= -5 and ask.as_tuple().exponent >= -5
        ):
            raise ValueError("Invalid EURUSD quote")
        runtime.tape.advance(runtime.tape.at + 1000)
        runtime.tape.quote("EURUSD", str(bid), str(ask))
        return None
    with runtime.factory.begin() as db:
        acct = service.account(db, ACCOUNT)
        if action == "create" and params.get("sample") in ("buy", "sell"):
            return service.save_plan(
                db,
                acct,
                s.SavePlan(
                    account_id=ACCOUNT,
                    idempotency_key="sample",
                    expected_version=0,
                    spec=example(params["sample"] == "buy"),
                ),
            )
        if action == "trend":
            from ..trading.managed_exit import preview_trend

            return preview_trend(
                db,
                acct,
                s.TrendPreview.model_validate(dict(params, account_id=ACCOUNT)),
                runtime.tape.at,
            )
        if action == "apply":
            return service.apply_plan(
                db, acct, s.ApplyPlan.model_validate(dict(params, account_id=ACCOUNT))
            )
        if action == "entry_stop":
            from ..trading.candle_stop import preview_stop

            return preview_stop(
                db, acct, s.StopPreview.model_validate(dict(params, account_id=ACCOUNT))
            )
        if action == "approve":
            return service.approve_plan(
                db, acct, s.ApprovePlan.model_validate(dict(params, account_id=ACCOUNT))
            )
        if action == "manual":
            q = s.SubmitCommand.model_validate(dict(params, account_id=ACCOUNT))
            plan = service.plan(db, acct, q.plan_id)
            from ..trading import models as m

            steps = db.get(m.Revision, (plan.id, q.version)).spec["steps"]
            if (
                len(steps) != 1
                or q.step_id != "manual"
                or steps[0]["intent"]["action"] not in ("close", "cancel", "modify")
            ):
                raise ValueError("Only broker ticket management allowed")
            return service.submit_command(db, acct, q)
        if action == "control":
            if "approved_version" not in params:
                return service.control_plan(
                    db, acct, s.ControlPlan.model_validate(dict(params, account_id=ACCOUNT))
                )
            return workflow_actions.change(
                db, acct, s.WorkflowControl.model_validate(dict(params, account_id=ACCOUNT))
            )
        if action in ("create", "inspect"):
            return None
        if action == "save":
            q = s.SavePlan.model_validate(dict(params, account_id=ACCOUNT))
            return service.save_plan(db, acct, q)
        if action == "review":
            return service.preview(db, acct, service.plan(db, acct, params["plan_id"]))
        if action == "preview":
            return workflow_actions.preview(
                db, acct, service.plan(db, acct, params["plan_id"]), ctx
            )
        if action == "activate":
            q = s.ApproveAndStart.model_validate(dict(params, account_id=ACCOUNT))
            return workflow_actions.start(db, acct, q, ctx)
        raise ValueError("Unsupported operation")


def handle(request):
    action = request["action"]
    checkpoint = request.get("checkpoint")
    if (action == "create") != (checkpoint is None):
        raise ValueError("Checkpoint required")
    with resume(checkpoint, request.get("page")) as runtime:
        params = request.get("params", {})
        trace = []
        blocked = None
        if runtime.modeled and action == "advance":
            from .minute_model import advance as move_minutes

            actions, blocked = move_minutes(runtime, request["page"])
            result = None
        elif runtime.modeled and action in {
            "preview",
            "activate",
            "control",
            "approve",
            "manual",
            "apply",
        }:
            result = operation(runtime, action, params)
            actions = [] if action == "preview" else runtime.pump()
        elif runtime.practice:
            if action not in {
                "create",
                "advance",
                "inspect",
                "save",
                "review",
                "trend",
                "entry_stop",
            }:
                raise ValueError("No verified historical trading quotes")
            if action in ("create", "advance"):
                from .example import heartbeat, sync

                with runtime.factory.begin() as db:
                    heartbeat(db)
                    sync(db, runtime.terminal)
                result = None
            else:
                result = operation(runtime, action, params)
            actions = []
        elif action in ("advance", "target"):
            actions, trace = (advance if action == "advance" else target)(runtime, params)
            result = None
        else:
            result = operation(runtime, action, params)
            actions = (
                []
                if action in ("inspect", "preview", "save", "trend", "review", "entry_stop")
                else runtime.pump()
            )
        with runtime.factory.begin() as db:
            acct = service.account(db, ACCOUNT)
            state = service.state(db, acct, workflow_view=True)
            for plan in state["plans"]:
                plan.update(service.plan_view(db, service.plan(db, acct, plan["id"])))
            history = plan_history.history(
                db, acct, s.PlanHistoryQuery(account_id=ACCOUNT, limit=100)
            )
            archive = {}
            if runtime.practice:
                from ..trading import archive_query

                if blocked:
                    archive["blocked"] = blocked
                archive["archive"] = archive_query.orders(
                    db, [acct], s.ArchiveQuery(account_id=ACCOUNT)
                )
            events = service.list_events(db, acct, s.EventQuery(account_id=ACCOUNT))
        bars = {
            frame: runtime.tape.closed(
                (runtime.practice or {}).get("symbol", "EURUSD"), frame, runtime.tape.at
            )[-512:]
            for frame in ("H1", "H4", "D1")
        }
        return dict(
            **archive,
            result=result,
            actions=actions,
            trace=trace,
            state=state,
            history=history,
            events=events,
            bars=bars,
            checkpoint=runtime.checkpoint(),
        )
