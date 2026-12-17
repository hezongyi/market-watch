"""Approval and explicit supervision for standalone deferred entries."""

from decimal import Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import Preference, now_ms
from . import models as m
from .domain import fail
from .schemas import PlanSpec


WAITABLE = {
    "NOT_READY", "QUOTE_STALE", "SPREAD_LIMIT", "PENDING_DISTANCE", "DEPENDENCY_PENDING",
    "EQUITY_PAUSED", "EQUITY_LIMIT", "EQUITY_BASIS_PENDING", "ACCOUNT_RISK_UNKNOWN",
    "ACCOUNT_RISK_LIMIT", "RISK_LIMIT", "MARGIN_LIMIT", "FX_QUOTE_STALE", "PROTECTION_CHANGED",
}


def mode(spec):
    if spec.attached or spec.external or spec.positions:
        return None
    first = spec.steps[0]
    if first.intent.action != "open":
        return None
    if spec.schema_version == 1 and first.condition.capture:
        return "capture"
    if (spec.schema_version == 2 and first.module == "entry" and first.condition.kind == "immediate"
            and first.intent.order_type in {"buy_limit", "sell_limit", "buy_stop", "sell_stop"}):
        return "pending"


def preference_key(plan, version):
    return f"entry-preparation:{plan.id}:{version}"


def prepared(db, plan):
    return db.get(Preference, preference_key(plan, plan.approved_version)) if plan.approved_version else None


def latest(db, row):
    revision = db.get(m.Revision, (row.id, row.version))
    return revision, PlanSpec.model_validate(revision.spec)


def review(db, acct, row):
    from .initial import validate
    from .order_target import contract
    from .service import demo_only_capture

    revision, spec = latest(db, row)
    kind = mode(spec)
    result = dict(plan_id=row.id, version=row.version, digest=revision.digest, issues=[], steps=[], immediate=[],
                  summary=revision.spec)
    try:
        if not kind or row.state != "draft" or row.approved_version is not None:
            fail("NOT_ENTRY_DRAFT", "请选择尚未批准的独立挂单或回撤捕捉草稿")
        at = now_ms()
        if at >= (spec.entry_deadline or spec.expires_at):
            fail("ENTRY_DEADLINE", "已超过入场期限")
        if kind == "pending":
            validate(db, acct, spec, at, result, configuration_only=True)
        else:
            if demo_only_capture(acct, spec):
                fail("DEMO_POLICY", "M1 回撤捕捉目前仅可用于模拟账户")
            first = spec.steps[0]
            rule = contract(acct, first.intent)
            if not Decimal(rule["lot_min"]) <= Decimal(first.intent.lots) <= Decimal(rule["lot_max"]):
                fail("LOT_STEP", "手数上限超出合约范围")
            for step in spec.steps[1:]:
                if (step.intent.position_step != first.id or step.intent.symbol != first.intent.symbol
                        or step.intent.rule_version != first.intent.rule_version or step.intent.price is not None
                        or step.intent.protection_policy != "bounded_risk_v1"
                        or (step.intent.sl is not None and Decimal(step.intent.sl) <= 0)):
                    fail("UNSUPPORTED_RULE", "成交后规则须绑定本次入场并保留止损")
        from .references import check_approval
        check_approval(db, revision.spec)
    except CapabilityError as error:
        result["issues"].append(error.code)
        result["steps"].append({"step_id": spec.steps[0].id, "error": error.result()})
    return result


def approve(db, acct, q):
    from .service import event, plan, plan_view

    row = plan(db, acct, q.plan_id)
    revision, spec = latest(db, row)
    if q.version != row.version or q.digest != revision.digest:
        fail("VERSION_CONFLICT", "计划已更新，请重新审阅")
    if row.approved_version == row.version and prepared(db, row):
        return plan_view(db, row)
    check = review(db, acct, row)
    if check["issues"]:
        error = check["steps"][-1]["error"]
        fail(check["issues"][0], error["message"])
    at = now_ms()
    revision.approved_at = at
    row.approved_version = row.version
    row.state = "approved"
    db.add(Preference(key=preference_key(row, row.version),
                      value={"mode": mode(spec), "started_at": None}))
    db.flush()
    event(db, acct, "plan_approved", {"version": row.version, "digest": revision.digest,
          "approved_by": "mobile-session", "approval_channel": "session_csrf"}, plan_id=row.id)
    return plan_view(db, row)


def start(db, acct, row, spec, preparation):
    from .service import event, plan_view

    if row.state == "active":
        return plan_view(db, row)
    if row.state not in {"approved", "paused_entries", "stopped"}:
        fail("PLAN_STOPPED", "此计划无法启动值守")
    at = now_ms()
    if at >= (spec.entry_deadline or spec.expires_at):
        fail("ENTRY_DEADLINE", "已超过入场期限")
    if row.state == "stopped" and db.scalar(select(m.Command.id).where(m.Command.plan_id == row.id).limit(1)):
        fail("RECONCILIATION_REQUIRED", "请先核对旧指令")
    if preparation.value["started_at"] is None:
        preparation.value = {**preparation.value, "started_at": at}
    row.state = "active"
    event(db, acct, "plan_control", {"control": "activate", "version": row.approved_version}, plan_id=row.id)
    return plan_view(db, row)


def expire_unsent(db, acct, plan, spec, at):
    from .service import event

    if at < (spec.entry_deadline or spec.expires_at):
        return False
    # A generation marks the irreversible boundary. Accepted commands are
    # expired by the command clock before this check.
    if db.scalar(select(m.Command.id).where(m.Command.plan_id == plan.id,
            m.Command.version == plan.approved_version, m.Command.generation.is_not(None)).limit(1)):
        return False
    plan.state = "expired"
    event(db, acct, "plan_expired", {"reason": "entry_deadline", "existing_positions_unchanged": True},
          plan_id=plan.id, key=f"entry-expired:{plan.id}:{plan.approved_version}")
    return True
