"""MCP trading tools share browser transactions; no approval capability exists."""

from ..capabilities.models import Empty, Record
from ..capabilities.registry import Capability
from ..storage import transaction
from . import archive_query, equity, monthly, plan_history, positions, service, templates
from . import models as m
from . import schemas as s


def register(registry):
    from ..simulation.sessions import CAPABILITY
    registry.register(CAPABILITY)
    from ..simulation import jobs
    for capability in (jobs.SUBMIT,jobs.REPLAY,jobs.GET,jobs.LIST):
        registry.register(capability)
    def list_accounts(ctx, q, db=None):
        if db is None:
            with transaction() as session:
                return list_accounts(ctx, q, session)
        return {"items": [service.account_summary(a) for a in service.visible_accounts(db, ctx)]}

    registry.register(Capability("trading_list_accounts", "List only accounts granted to this credential. "
                                 "Use the explicit account id on all plan and command calls.",
                                 Empty, Record, frozenset({"trading:read"}), "read", list_accounts))
    def save_template(ctx, q, db=None):
        if db is None:
            with transaction() as session:
                return save_template(ctx,q,session)
        acct = service.account_unlocked(db,q.account_id,ctx,write=True)
        return templates.save_template(db,acct,q,ctx.agent_id)

    registry.register(Capability("trading_save_template","Save a reusable module or plan recipe, or archive it. No execution.",
        s.SaveTemplate, Record, frozenset({"trading:write"}), "write", save_template))
    from .candle_stop import preview_stop
    from .scale_review import estimate
    from .workflow import mcp_view, page
    entries = [
        ("trading_plan_summary", s.WorkflowQuery, "read",
         lambda db,a,q: page(db,a,limit=q.limit,group=q.group,cursor=q.cursor)),
        ("trading_preview_entry_stop", s.StopPreview, "read", preview_stop),
        ("trading_estimate_scale", s.ScaleEstimate, "read", estimate),
        ("trading_list_templates", s.TemplateQuery, "read", templates.list_templates),
        ("trading_list_positions", s.PositionQuery, "read", positions.list_positions),
        ("trading_get_group", s.GroupQuery, "read", positions.get_group),
        ("trading_archive_orders", s.ArchiveQuery, "read", archive_query.orders),
        ("trading_plan_history", s.PlanHistoryQuery, "read", plan_history.history),
        ("trading_archive_detail", s.ArchiveDetail, "read", archive_query.detail),
        ("trading_get_state", s.StateQuery, "read", lambda db, a, q: service.state(db, a, q)),
        ("trading_monthly_pnl", s.MonthlyQuery, "read", monthly.history),
        ("trading_monthly_orders", s.MonthlyOrdersQuery, "read", monthly.orders),
        ("trading_equity_history", s.EquityHistoryQuery, "read", equity.history),
        ("trading_list_events", s.EventQuery, "read", service.list_events),
        ("trading_get_plan", s.PlanQuery, "read", lambda db, a, q: service.plan_view(db, service.plan(db, a, q.plan_id))),
        ("trading_preview_plan", s.PlanQuery, "read", lambda db, a, q: service.preview(db, a, service.plan(db, a, q.plan_id))),
        ("trading_get_command", s.CommandQuery, "read", lambda db, a, q: service.get_command(db, a, q.command_id)),
        ("trading_save_plan", s.SavePlan, "write", lambda db, a, q: service.idempotent(db, a, q, service.save_plan)),
        ("trading_submit_command", s.SubmitCommand, "write", service.submit_command),
        ("trading_control_plan", s.ControlPlan, "write", lambda db, a, q: service.idempotent(db, a, q, service.control_plan)),
    ]
    for name, model, effect, operation in entries:
        def handler(ctx, q, db=None, *, op=operation, write=effect == "write", capability_name=name):
            if not write or op in (templates.list_templates, positions.list_positions, positions.get_group, archive_query.orders, archive_query.detail, monthly.history, monthly.orders, equity.history, plan_history.history):
                if db is not None:
                    return op(db, service.review_account(db, q.account_id, ctx), q)
                with transaction() as session:
                    return op(session, service.review_account(session, q.account_id, ctx), q)
            if capability_name == "trading_save_plan":
                def save_plan(session):
                    acct = service.account_unlocked(session, q.account_id, ctx, write=True, allow_unknown=True)
                    if service.is_unapproved_draft(session, acct, q.plan_id, q.spec):
                        operation = service.save_plan if q.plan_id is None else service.save_draft_plan
                        return service.idempotent(session, acct, q, operation, operation_name="save_plan")
                    locked = service.account(session, q.account_id, ctx, write=True)
                    return op(session, locked, q)

                if db is not None:
                    return save_plan(db)
                with transaction() as session:
                    return save_plan(session)
            if capability_name == "trading_control_plan" and q.control == "activate":
                def activate(session):
                    from .domain import fail
                    from .entry_preparation import prepared
                    acct = service.account(session,q.account_id,ctx,write=True)
                    plan = service.plan(session,acct,q.plan_id,lock=True)
                    if prepared(session,plan) or session.get(m.PlanControl,plan.id):
                        fail("MOBILE_APPROVAL_REQUIRED","请在手机端启动动态值守")
                    return op(session,acct,q)
                if db is not None:
                    return activate(db)
                with transaction() as session:
                    return activate(session)
            if capability_name == "trading_control_plan" and q.control == "archive":
                def archive(session):
                    acct = service.account_unlocked(session, q.account_id, ctx, write=True, allow_unknown=True)
                    if session.get(m.Request, (acct.id, q.idempotency_key)) or service.is_database_only_archive(
                            session, acct, q.plan_id, q.version):
                        return service.idempotent(session, acct, q, service.control_plan_archive,
                                                  operation_name="control_plan")
                    locked = service.account(session, q.account_id, ctx, write=True, allow_unknown=True)
                    return op(session, locked, q)

                if db is not None:
                    return archive(db)
                with transaction() as session:
                    return archive(session)
            if db is not None:
                return op(db, service.account(db, q.account_id, ctx, write=write), q)
            with transaction() as session:
                return op(session, service.account(session, q.account_id, ctx, write=write), q)
        def scoped_response(ctx, q, db=None, *, invoke=handler, key=name):
            result = invoke(ctx, q, db)
            return mcp_view(result) if key in {
                "trading_get_plan", "trading_plan_summary", "trading_get_state",
                "trading_save_plan", "trading_control_plan"
            } else result

        registry.register(Capability(name, "Account-scoped MT4 trading. Mobile approval, explicit account grant and fixed revision required. Accepted is not filled; query the same command after timeout.",
                                     model, Record, frozenset({"trading:" + effect}), effect, scoped_response))
