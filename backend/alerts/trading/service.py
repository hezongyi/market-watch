"""The transaction-only trading Interface. Never performs terminal/network IO."""

from sqlalchemy import select

from ..storage import now_ms, uid
from . import models as m
from .domain import ACTIVE, blockers, check_intent, digest, fail, order_hash
from .schemas import PlanSpec


def account(db, account_id, ctx=None, *, write=False):
    # Serializes browser/MCP/worker/bridge on the same account, not on credentials.
    row = db.scalar(select(m.Account).where(m.Account.id == account_id).with_for_update())
    if row is None:
        fail("NOT_FOUND", "Unknown trading account")
    if ctx is not None:
        grant = db.get(m.Grant, (ctx.agent_id, account_id))
        if not grant or (write and not grant.write):
            fail("FORBIDDEN", "Credential is not granted this account/action")
    if write and db.scalar(select(m.Command.id).where(m.Command.account_id == account_id,
                                                     m.Command.state == "unknown")):
        fail("RESULT_UNKNOWN", "Account mutations are frozen until the broker result is verified")
    if row.identity["environment"] != "demo":
        fail("DEMO_ONLY", "This implementation only accepts demo bindings")
    return row


def ensure_mutable(db, acct):
    if db.scalar(select(m.Command.id).where(m.Command.account_id == acct.id, m.Command.state == "unknown")):
        fail("RESULT_UNKNOWN", "Account mutations are frozen until the broker result is verified")


def event(db, acct, kind, payload, *, plan_id=None, command_id=None, key=None, occurred_at=None):
    key = key or uid()
    if db.scalar(select(m.Event.id).where(m.Event.account_id == acct.id, m.Event.source_key == key)):
        return
    db.add(m.Event(account_id=acct.id, source_key=key, plan_id=plan_id, command_id=command_id,
                   kind=kind, payload=payload, occurred_at=occurred_at))


def command_view(row):
    return {k: getattr(row, k) for k in ("id", "account_id", "request_id", "plan_id", "version",
            "step_id", "payload", "state", "expires_at", "updated_at", "result")}


def state(db, acct):
    snap = dict(acct.snapshot)
    snap.pop("identity", None)
    snap["orders"] = [{**o, "expected_order_hash": order_hash(o)} for o in snap.get("orders", [])]
    blocked = blockers(acct, now_ms())
    if db.scalar(select(m.Command.id).where(m.Command.account_id == acct.id, m.Command.state == "unknown")):
        blocked.append("RESULT_UNKNOWN")
    identity = {**acct.identity, "login": "••••" + acct.identity["login"][-3:]}
    return {"id": acct.id, "identity": identity, "observed_at": acct.observed_at,
            "blockers": blocked, "snapshot": snap, "generation": acct.generation,
            "plans": [plan_view(db, p) for p in db.scalars(select(m.Plan).where(m.Plan.account_id == acct.id))]}


def plan(db, acct, plan_id):
    row = db.get(m.Plan, plan_id)
    if not row or row.account_id != acct.id:
        fail("NOT_FOUND", "Unknown plan on this account")
    return row


def plan_view(db, row):
    revision = db.get(m.Revision, (row.id, row.version))
    approved = db.get(m.Revision, (row.id, row.approved_version)) if row.approved_version else None
    return {"id": row.id, "account_id": row.account_id, "version": row.version,
            "approved_version": row.approved_version, "state": row.state,
            "spec": revision.spec, "digest": revision.digest,
            "approved_spec": approved.spec if approved else None,
            "commands": [command_view(c) for c in db.scalars(select(m.Command).where(m.Command.plan_id == row.id))]}


def idempotent(db, acct, query, operation):
    body = query.model_dump(mode="json", exclude={"idempotency_key"}, exclude_unset=True)
    intent = digest({"operation": operation.__name__, "body": body})
    existing = db.get(m.Request, (acct.id, query.idempotency_key))
    if existing:
        if existing.intent_hash != intent:
            fail("IDEMPOTENCY_CONFLICT", "Request ID already has another intent")
        return existing.result
    result = operation(db, acct, query)
    db.add(m.Request(account_id=acct.id, key=query.idempotency_key, intent_hash=intent, result=result))
    db.flush()
    return result


def save_plan(db, acct, q):
    ensure_mutable(db, acct)
    if q.spec.expires_at <= now_ms():
        fail("PLAN_EXPIRED", "Plan expiry must be in the future")
    if q.plan_id:
        row = plan(db, acct, q.plan_id)
    else:
        row = m.Plan(id=uid(), account_id=acct.id, version=0, state="draft")
        db.add(row)
    if row.version != q.expected_version:
        fail("VERSION_CONFLICT", "Reload current plan before editing")
    row.version += 1
    spec = q.spec.model_dump(mode="json", exclude_unset=True)
    db.flush()
    db.add(m.Revision(plan_id=row.id, version=row.version, account_id=acct.id, spec=spec, digest=digest(spec)))
    # Existing positions stay with their immutable approved revision.
    db.flush()
    event(db, acct, "plan_saved", {"version": row.version}, plan_id=row.id)
    return plan_view(db, row)


def preview(db, acct, row):
    spec = PlanSpec.model_validate(db.get(m.Revision, (row.id, row.version)).spec)
    issues = blockers(acct, now_ms())
    if spec.expires_at <= now_ms():
        issues.append("PLAN_EXPIRED")
    checks = []
    from ..capabilities.context import CapabilityError
    for step in spec.steps:
        if step.intent.position_step:
            checks.append({"step_id": step.id, "check": {"deferred": "confirmed original position required"}})
            continue
        try:
            check = check_intent(acct, step.intent.model_dump(exclude_unset=True), now_ms(),
                                 risk_limit=spec.max_account_risk_usd)
            checks.append({"step_id": step.id, "check": check})
        except CapabilityError as error:
            checks.append({"step_id": step.id, "error": error.result()})
            issues.append(error.code)
    return {"plan_id": row.id, "version": row.version, "issues": sorted(set(issues)), "steps": checks,
            "summary": spec.model_dump(mode="json", exclude_unset=True)}


def approve_plan(db, acct, q):
    ensure_mutable(db, acct)
    row = plan(db, acct, q.plan_id)
    rev = db.get(m.Revision, (row.id, row.version))
    if row.version != q.version or rev.digest != q.digest:
        fail("VERSION_CONFLICT", "Confirmation must match the reviewed version and digest")
    if row.approved_version and row.approved_version != q.version:
        fail("APPROVAL_IN_USE", "Create a separate plan while an approved revision has exposure")
    check = preview(db, acct, row)
    if check["issues"]:
        fail("PREVIEW_BLOCKED", ", ".join(check["issues"]))
    rev.approved_at = now_ms()
    row.approved_version = row.version
    row.state = "approved"
    event(db, acct, "plan_approved", {"version": row.version, "digest": rev.digest}, plan_id=row.id)
    return plan_view(db, row)


def approved(db, acct, q, *, allow_expired=False):
    row = plan(db, acct, q.plan_id)
    if q.version != row.approved_version:
        fail("NOT_APPROVED", "Only the immutable approved revision can execute")
    rev = db.get(m.Revision, (row.id, q.version))
    if not rev.approved_at:
        fail("NOT_APPROVED", "Mobile user approval required")
    spec = PlanSpec.model_validate(rev.spec)
    if spec.expires_at <= now_ms() and not allow_expired:
        fail("PLAN_EXPIRED", "Approved plan expired")
    return row, spec


def submit_command(db, acct, q, *, triggered=False):
    # Retry returns the existing command even after expiry or a changed snapshot.
    existing = db.scalar(select(m.Command).where(m.Command.account_id == acct.id,
                                                  m.Command.request_id == q.idempotency_key))
    expected = digest({"plan_id": q.plan_id, "version": q.version, "step_id": q.step_id})
    if existing:
        if existing.intent_hash != expected:
            fail("IDEMPOTENCY_CONFLICT", "Request ID already has another intent")
        return command_view(existing)
    row, spec = approved(db, acct, q, allow_expired=triggered)
    step = next((s for s in spec.steps if s.id == q.step_id), None)
    if not step:
        fail("NOT_APPROVED", "Step is outside the approved plan")
    expiry_step = step.condition.kind == "expiry" and step.intent.action == "cancel"
    if spec.expires_at <= now_ms() and not expiry_step:
        fail("PLAN_EXPIRED", "Only an approved expiry cancellation may run after expiry")
    if expiry_step and spec.expires_at > now_ms():
        fail("CONDITION_REQUIRED", "The approved cancellation is only available at expiry")
    previous = db.scalar(select(m.Command).where(m.Command.plan_id == row.id,
                         m.Command.version == q.version, m.Command.step_id == step.id))
    if previous:
        return command_view(previous)
    if row.state not in {"approved", "active", "paused_entries", "expiring"}:
        fail("PLAN_STOPPED", "Management is stopped")
    if row.state == "paused_entries" and step.intent.action == "open":
        fail("ENTRIES_PAUSED", "New entries are paused")
    if step.condition.kind != "immediate" and not triggered:
        fail("CONDITION_REQUIRED", "Only the background evaluator may submit a conditional step")
    if step.after:
        dependency = db.scalar(select(m.Command).where(m.Command.plan_id == row.id,
                           m.Command.version == q.version, m.Command.step_id == step.after))
        if not dependency or dependency.state != "succeeded":
            fail("DEPENDENCY_PENDING", "Previous step has not been confirmed")
    if db.scalar(select(m.Command.id).where(m.Command.account_id == acct.id, m.Command.state.in_(ACTIVE))):
        fail("RECONCILIATION_REQUIRED", "An account command is pending or unknown; do not resubmit")
    from .management import resolve_position

    payload = resolve_position(db, acct, row.id, q.version, step.intent)
    check_intent(acct, payload, now_ms(), risk_limit=spec.max_account_risk_usd)
    cmd = m.Command(id=uid(), account_id=acct.id, request_id=q.idempotency_key,
                    plan_id=row.id, version=q.version, step_id=step.id, intent_hash=expected,
                    payload=payload, state="accepted", expires_at=now_ms() + 30_000 if expiry_step else min(spec.expires_at, now_ms() + 30_000))
    db.add(cmd)
    db.flush()
    event(db, acct, "command_accepted", {"state": "accepted"}, plan_id=row.id, command_id=cmd.id)
    return command_view(cmd)


def control_plan(db, acct, q):
    ensure_mutable(db, acct)
    row, _ = approved(db, acct, q)
    row.state = {"activate": "active", "pause_entries": "paused_entries", "stop_management": "stopped"}[q.control]
    event(db, acct, "plan_control", {"control": q.control, "version": q.version}, plan_id=row.id)
    return plan_view(db, row)


def get_command(db, acct, command_id):
    row = db.get(m.Command, command_id)
    if not row or row.account_id != acct.id:
        fail("NOT_FOUND", "Unknown command on this account")
    return command_view(row)


def list_events(db, acct, q):
    stmt = select(m.Event).where(m.Event.account_id == acct.id)
    if q.plan_id:
        stmt = stmt.where(m.Event.plan_id == q.plan_id)
    if q.command_id:
        stmt = stmt.where(m.Event.command_id == q.command_id)
    if q.before:
        cursor = db.get(m.Event, q.before)
        if not cursor or cursor.account_id != acct.id:
            fail("INVALID_CURSOR", "Unknown event cursor")
        stmt = stmt.where((m.Event.observed_at < cursor.observed_at) |
                          ((m.Event.observed_at == cursor.observed_at) & (m.Event.id < cursor.id)))
    rows = list(db.scalars(stmt.order_by(m.Event.observed_at.desc(), m.Event.id.desc()).limit(q.limit + 1)))
    return {"items": [{k: getattr(e, k) for k in ("id", "plan_id", "command_id", "kind", "occurred_at",
                                                "observed_at", "payload")} for e in rows[:q.limit]],
            "next_cursor": rows[q.limit - 1].id if len(rows) > q.limit else None}
