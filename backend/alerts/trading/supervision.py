"""Per-approved-version checks, committed with the decision."""
from .. import runtime_health
from ..storage import Preference, now_ms
from .domain import ACTIVE, fail


def key(plan):
    return f"supervision:{plan.id}:{plan.approved_version}"


def record(db, plan, *, reason=None, input_at=None):
    at = now_ms()
    row = db.get(Preference, key(plan))
    previous = row.value if row else {}
    if previous and reason == previous["reason"] and 0 <= at - previous["last_checked_at"] < 5000:
        return
    if not row:
        row = Preference(key=key(plan))
        db.add(row)
    row.value = dict(last_checked_at=at, reason=reason, input_at=input_at,
                     last_evaluated_at=previous.get("last_evaluated_at") if reason else at)


def adds_risk(payload):
    return payload["action"] == "open" or (payload["action"] == "modify" and payload.get("price") is not None)


def unavailable(db, spec, account_id=None):
    from ..storage import CompositeRevision, MarketDataset, RealtimeMapping
    from .references import bindings

    roles = ["trading_management"]
    for binding in bindings(spec):
        if binding["composite_id"].startswith("mt4-btc:"):
            continue
        revision = db.get(CompositeRevision, binding["revision_id"])
        if revision:
            mapping = db.get(RealtimeMapping, revision.mapping_id)
            if mapping and db.get(MarketDataset, mapping.target_dataset_id).identity["source"] == "mt4":
                roles.append("mt4_continuation")
                break
    for item in runtime_health.summary(db, roles):
        errors = (item.get("watermark") or {}).get("errors") if isinstance(item.get("watermark"), dict) else None
        if (item["role"] == "trading_management" and errors and account_id and account_id not in errors
                and item["state"] == "failed" and account_id in item["watermark"].get("healthy", [])):
            continue
        if item["role"] == "mt4_continuation" and errors and account_id and account_id not in errors and (
                item["state"] == "failed" and account_id in item["watermark"].get("confirmed_end", {})):
            continue
        if item.get("error_type") or not item.get("last_success_at") or item["state"] in {"stale", "failed"}:
            return item["role"]


def require_runtime(db, spec, account_id=None):
    if spec.get("management_end")=="until_flat":
        from .workflow_actions import require_capability
        require_capability(db)
    if role := unavailable(db, spec, account_id):
        fail("NOT_READY", f"等待值守进程恢复 ({role})")


def view(db, plan, spec, watch, commands):
    row = db.get(Preference, key(plan))
    data = row.value if row else {}
    pending = next((c for c in commands if c.state == "unknown"), None)
    pending = pending or next((c for c in commands if c.state in ACTIVE), None)
    checked = data.get("last_checked_at")
    reason = data.get("reason")
    if reason == "BROKER_ACTION_BLOCKED" and (not pending or pending.state != "unknown"):
        status = "waiting"
    elif pending and pending.state == "accepted" and reason and pending.payload["action"] == "open":
        from .entry_preparation import prepared
        if prepared(db, plan):
            status = "waiting"
        else:
            status, reason = "pending", pending.state
    elif pending:
        status = "unknown" if pending.state == "unknown" else "pending"
        reason = pending.state
    elif plan.state not in {"active", "paused_entries", "expiring"}:
        status, reason = "inactive", plan.state
    elif role := unavailable(db, spec, plan.account_id):
        status, reason = "interrupted", role
    elif plan.state == "paused_entries":
        status, reason = "paused", "ENTRIES_PAUSED"
    elif not checked or now_ms() - checked >= runtime_health.STALE_MS:
        status, reason = "waiting", "CHECK_PENDING"
    elif reason:
        status = "waiting"
    else:
        status = "watching"
    next_action = {"unknown": "核对原指令结果", "pending": "等待券商回执",
                   "interrupted": "等待值守进程恢复"}.get(status, watch.get("next"))
    if reason == "EXECUTION_NOT_READY":
        next_action = "等待券商执行条件恢复"
    elif reason == "QUOTE_STALE":
        next_action = "等待有效交易报价"
    elif reason == "SPREAD_LIMIT":
        next_action = "等待点差回落"
    elif reason == "ANALYSIS_INPUT_PENDING":
        next_action = "等待行情核验"
    elif reason == "OPENING_WAIT":
        next_action = "等待开市报价稳定并核对入场边界"
    elif reason == "MARKET_CLOSED":
        next_action = "等待开市后核验挂单条件"
    elif reason == "PENDING_EXPIRY_UNVERIFIED":
        next_action = "等待 MT4 确认挂单到期能力"
    elif reason == "BROKER_ACTION_BLOCKED":
        next_action = "核对计划关联的持仓或到期待撤挂单"
    return dict(status=status, reason=reason, last_checked_at=checked,
                last_evaluated_at=data.get("last_evaluated_at"), input_at=data.get("input_at"),
                next_action=next_action, command_id=pending.id if pending else None)



def watching_total(db, account_id):
    """Match view's watching/waiting states across all pages, without loading plan histories."""
    from sqlalchemy import select

    from . import models as m
    from .references import bindings

    pending=select(m.Command.id).where(m.Command.account_id==account_id,
        m.Command.plan_id==m.Plan.id,m.Command.state.in_(ACTIVE)).exists()
    specs=db.scalars(select(m.Revision.spec).join(m.Plan,(m.Plan.id==m.Revision.plan_id)&
        (m.Plan.approved_version==m.Revision.version)).where(m.Plan.account_id==account_id,
        m.Plan.state.in_(("active","expiring")),~pending))
    health={}
    total=0
    for spec in specs:
        key=tuple(sorted((b["composite_id"],b["revision_id"]) for b in bindings(spec)))
        if key not in health:
            health[key]=unavailable(db,spec,account_id)
        total+=health[key] is None
    return total
