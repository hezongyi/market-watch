"""Session-only actions. Request evidence is committed in the same transaction as activation."""

import hmac

from sqlalchemy import select

from ..storage import now_ms
from . import entry_preparation, service
from . import models as m
from .domain import digest, fail
from .supervision import require_runtime

START = "approve_and_start"


def control(db, row):
    state = db.get(m.PlanControl, row.id)
    if not state:
        state = m.PlanControl(account_id=row.account_id, plan_id=row.id, sequence=0, facts={})
        db.add(state)
        db.flush()
    return state


def record(db, row, **updates):
    state = control(db, row)
    state.sequence += 1
    state.facts = {**state.facts, **updates, "changed_at": now_ms()}
    db.flush()
    return state


def signature(acct, ctx, plan_id, version, spec_digest, deadline):
    content = digest(
        [
            "workflow-review-v1",
            ctx.session,
            acct.id,
            acct.identity,
            plan_id,
            version,
            spec_digest,
            deadline,
        ]
    )
    return hmac.digest(acct.token_hash.encode(), content.encode(), "sha256").hex()


def preview(db, acct, row, ctx):
    result = entry_preparation.review(db, acct, row)
    if ctx.workflow and not result["issues"] and acct.identity["environment"] == "demo":
        expiry = now_ms() + 300_000
        result["activation"] = {
            "expires": expiry,
            "token": signature(acct, ctx, row.id, row.version, result["digest"], expiry),
            "enabled": acct.enabled,
        }
    return result


def start(db, acct, q, ctx):
    if not ctx.workflow or acct.identity["environment"] != "demo":
        fail("CLIENT_UPDATE_REQUIRED", "本账户暂未开放组合启动，请单独批准")
    if not acct.enabled:
        fail("ACCOUNT_DISABLED", "交易已关闭，可选择仅批准")
    if q.expires <= now_ms() or not hmac.compare_digest(
        q.token, signature(acct, ctx, q.plan_id, q.version, q.digest, q.expires)
    ):
        fail("REVIEW_CHANGED", "审阅已失效，请重新审阅")
    service.ensure_mutable(db, acct)
    row = service.plan(db, acct, q.plan_id, lock=True)
    revision, spec = entry_preparation.latest(db, row)
    if (
        row.state != "draft"
        or row.approved_version
        or q.version != row.version
        or revision.digest != q.digest
    ):
        fail("VERSION_CONFLICT", "计划已变化，请刷新查看当前版本")
    if entry_preparation.mode(spec) not in ("pending", "capture", "signal"):
        fail("INVALID_ENTRY", "仅支持单票条件入场")
    if db.scalar(select(m.Command.id).where(m.Command.plan_id == row.id).limit(1)) or db.scalar(
        select(m.Assignment.position_id).where(m.Assignment.plan_id == row.id).limit(1)
    ):
        fail("RECONCILIATION_REQUIRED", "请核对已有交易记录")
    require_runtime(db, revision.spec, acct.id)
    entry_preparation.approve(db, acct, q)
    record(db, row, started_version=q.version)
    return entry_preparation.start(db, acct, row, spec, entry_preparation.prepared(db, row))


def invoke(db, acct, q, ctx, operation, operation_name=START):
    key = (acct.id, q.idempotency_key)
    previous = db.get(m.WorkflowReceipt, key)
    if previous and (previous.subject != ctx.agent_id or previous.operation != operation_name):
        fail("IDEMPOTENCY_CONFLICT", "请求身份不一致")
    result = service.idempotent(db, acct, q, operation, operation_name=operation_name)
    if not previous:
        db.add(
            m.WorkflowReceipt(
                account_id=acct.id,
                key=q.idempotency_key,
                subject=ctx.agent_id,
                operation=operation_name,
            )
        )
        db.flush()
    return result


def lookup(db, acct, q, ctx):
    key = (acct.id, q.idempotency_key)
    receipt = db.get(m.WorkflowReceipt, key)
    if not receipt or receipt.subject != ctx.agent_id or receipt.operation != START:
        return {"found": False}
    original = db.get(m.Request, key)
    body = q.model_dump(mode="json", exclude={"idempotency_key"}, exclude_unset=True)
    if original.intent_hash != digest({"operation": START, "body": body}):
        fail("IDEMPOTENCY_CONFLICT", "请求内容不一致")
    return {"found": True, "plan_id": q.plan_id, "version": q.version, "operation": START}
