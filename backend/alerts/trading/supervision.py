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


def unavailable(db, spec):
    roles = ["trading_management"]
    if any(((s.get("condition") or {}).get("capture") or {}).get("composite_id", "").startswith("mt4-btc:")
           for s in spec["steps"]):
        roles.append("mt4_continuation")
    for item in runtime_health.summary(db, roles):
        if item.get("error_type") or not item.get("last_success_at") or item["state"] in {"stale", "failed"}:
            return item["role"]


def require_runtime(db, spec):
    if runtime_health.settings.trading_runtime_enabled and (role := unavailable(db, spec)):
        fail("NOT_READY", f"等待值守进程恢复 ({role})")


def view(db, plan, spec, watch, commands):
    row = db.get(Preference, key(plan))
    data = row.value if row else {}
    pending = next((c for c in commands if c.state == "unknown"), None)
    pending = pending or next((c for c in commands if c.state in ACTIVE), None)
    checked = data.get("last_checked_at")
    reason = data.get("reason")
    if pending:
        status = "unknown" if pending.state == "unknown" else "pending"
        reason = pending.state
    elif plan.state not in {"active", "paused_entries", "expiring"}:
        status, reason = "inactive", plan.state
    elif role := unavailable(db, spec):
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
    return dict(status=status, reason=reason, last_checked_at=checked,
                last_evaluated_at=data.get("last_evaluated_at"), input_at=data.get("input_at"),
                next_action=next_action, command_id=pending.id if pending else None)
