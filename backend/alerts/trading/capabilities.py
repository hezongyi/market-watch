"""MCP trading tools share browser transactions; no approval capability exists."""

from ..capabilities.models import Empty, Record
from ..capabilities.registry import Capability
from ..storage import transaction
from . import archive_query, equity, monthly, plan_history, positions, service, templates
from . import schemas as s


def register(registry):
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
        acct = service.account(db,q.account_id,ctx,write=True)
        return templates.save_template(db,acct,q,ctx.agent_id)

    registry.register(Capability("trading_save_template","Save a reusable module or plan recipe, or archive it. No execution.",
        s.SaveTemplate, Record, frozenset({"trading:write"}), "write", save_template))
    entries = [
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
        def handler(ctx, q, db=None, *, op=operation, write=effect == "write"):
            if op in (templates.list_templates, positions.list_positions, positions.get_group, archive_query.orders, archive_query.detail, monthly.history, monthly.orders, equity.history, plan_history.history):
                if db is not None:
                    return op(db, service.review_account(db, q.account_id, ctx), q)
                with transaction() as session:
                    return op(session, service.review_account(session, q.account_id, ctx), q)
            if db is not None:
                return op(db, service.account(db, q.account_id, ctx, write=write), q)
            with transaction() as session:
                return op(session, service.account(session, q.account_id, ctx, write=write), q)
        registry.register(Capability(name, "Account-scoped MT4 trading. Mobile approval, explicit account grant and fixed revision required. Accepted is not filled; query the same command after timeout.",
                                     model, Record, frozenset({"trading:" + effect}), effect, handler))
