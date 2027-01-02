"""Session-only actions. Request evidence is committed in the same transaction as activation."""

import hmac

from sqlalchemy import select

from ..storage import now_ms
from . import entry_preparation, service
from . import models as m
from .domain import digest, fail
from .order_target import managed_pending, rolling_entry
from .supervision import require_runtime
from .watch_policy import workflow_allowed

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


def advance_if_tracked(db, row):
    """Invalidate outstanding mobile reviews without enrolling legacy plans."""
    if db.get(m.PlanControl, row.id):
        record(db, row)


def signature(db, acct, ctx, row, spec_digest, deadline):
    state = db.get(m.PlanControl, row.id)
    content = digest(
        [
            "workflow-review-v1",
            ctx.session,
            acct.id,
            acct.identity,
            row.id,
            row.version,
            row.approved_version,
            row.state,
            state.sequence if state else 0,
            spec_digest,
            deadline,
        ]
    )
    return hmac.digest(acct.token_hash.encode(), content.encode(), "sha256").hex()


def reviewed_terms(acct, result):
    from .watch_policy import enabled

    if not enabled(acct):
        return result["digest"]
    first = result["steps"][0]
    keys = ("price", "trend", "stop", "tp", "lots", "allocation", "worst_risk",
            "fee_basis", "fee_usd", "ticket_fees", "account_risk", "available")
    return digest([result["digest"], {k: first.get(k) for k in keys}, bool(result.get("deferred_entry"))])


def preview(db, acct, row, ctx):
    result = entry_preparation.review(db, acct, row)
    if ctx.workflow and not result["issues"] and workflow_allowed(
            acct, bool((result.get("summary") or {}).get("entry_policy"))):
        expiry = now_ms() + 300_000
        result["activation"] = {
            "expires": expiry,
            "token": signature(db, acct, ctx, row, reviewed_terms(acct, result), expiry),
            "enabled": result["can_start"],
        }
    return result


def start(db, acct, q, ctx):
    if not ctx.workflow:
        fail("CLIENT_UPDATE_REQUIRED", "本账户暂未开放组合启动，请单独批准")
    if not acct.enabled:
        fail("ACCOUNT_DISABLED", "交易已关闭，可选择仅批准")
    row = service.plan(db, acct, q.plan_id, lock=True)
    require_capability(db)
    from .watch_policy import enabled
    if q.expires <= now_ms() or (not enabled(acct) and not hmac.compare_digest(
        q.token, signature(db, acct, ctx, row, q.digest, q.expires)
    )):
        fail("REVIEW_CHANGED", "审阅已失效，请重新审阅")
    service.ensure_mutable(db, acct)
    row = service.plan(db, acct, q.plan_id, lock=True)
    revision, spec = entry_preparation.latest(db, row)
    if not workflow_allowed(acct, spec.touch):
        fail("CLIENT_UPDATE_REQUIRED", "当前账户未开放此类组合启动")
    replacing = replacement(db, acct, row, spec)
    if (
        ((row.state != "draft" or row.approved_version) and not replacing)
        or q.version != row.version
        or revision.digest != q.digest
    ):
        fail("VERSION_CONFLICT", "计划已变化，请刷新查看当前版本")
    if entry_preparation.mode(spec) not in ("pending", "capture", "signal"):
        fail("INVALID_ENTRY", "仅支持单票条件入场")
    if (
        not replacing
        and db.scalar(select(m.Command.id).where(m.Command.plan_id == row.id).limit(1))
    ) or db.scalar(select(m.Assignment.position_id).where(m.Assignment.plan_id == row.id).limit(1)):
        fail("RECONCILIATION_REQUIRED", "请核对已有交易记录")
    require_runtime(db, revision.spec, acct.id)
    entry_preparation.approve(db, acct, q, ctx=ctx)
    record(db, row, started_version=q.version)
    return entry_preparation.start(db, acct, row, spec, entry_preparation.prepared(db, row))


def invoke(db, acct, q, ctx, operation, operation_name=START):
    key = (acct.id, q.idempotency_key)
    result = service.idempotent(db, acct, q, operation, operation_name=operation_name)
    # Check ownership under the same transaction advisory lock, including archive races.
    previous = db.get(m.WorkflowReceipt, key)
    if previous and (previous.subject != ctx.agent_id or previous.operation != operation_name):
        fail("IDEMPOTENCY_CONFLICT", "请求身份不一致")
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
    if not receipt or receipt.subject != ctx.agent_id:
        return {"found": False}
    original = db.get(m.Request, key)
    body = q.model_dump(mode="json", exclude={"idempotency_key"}, exclude_unset=True)
    if original.intent_hash != digest({"operation": receipt.operation, "body": body}):
        fail("IDEMPOTENCY_CONFLICT", "请求内容不一致")
    return {"found": True, "plan_id": q.plan_id or original.result.get("id"),
            "version": getattr(q, "version", original.result.get("version")),
            "operation": receipt.operation,
            **({"command_id": original.result["command_id"]} if receipt.operation == "approve_retry" else {})}


def withdrawn(db, row):
    state = db.get(m.PlanControl, row.id)
    return bool(state and state.facts.get("withdrawn") == row.version)


def change(db, acct, q):
    from . import scale_engine
    from .domain import ACTIVE
    from .schemas import PlanSpec
    from .supervision import adds_risk

    row = service.plan(db, acct, q.plan_id, lock=True)
    state = control(db, row)
    if q.control == "review_gap":
        from ..storage import Preference
        from .workflow import read

        db.get(Preference, "oms.watch_gaps." + acct.id, with_for_update=True, populate_existing=True)
        view = read(db, acct, row.id)[0]["workflow"]
        gap = view["watch_gap"]
        if (not view["controls_enabled"] or view["phase"] != "gap_review" or not gap
                or not gap.get("recovered_at") or gap["id"] != q.gap_id or q.rule_id
                or row.version != q.version or row.approved_version != q.approved_version
                or state.sequence != q.control_seq):
            fail("VERSION_CONFLICT", "值守记录已变化，请刷新后重新核对")
        record(db, row, reviewed_gap=q.gap_id)
        service.event(db, acct, "plan_control", dict(control=q.control, gap=gap,
                      version=row.approved_version, control_seq=state.sequence), plan_id=row.id)
        db.flush()
        return service.plan_view(db, row)
    approved = db.get(m.Revision, (row.id, row.approved_version)) if row.approved_version else None
    touch = bool(approved and approved.spec.get("entry_policy"))
    reducing = (acct.identity["environment"] == "live" and touch
                and q.control in {"pause_risk", "cancel_entry", "withdraw"})
    if (
        not (reducing or workflow_allowed(acct, touch))
        or q.version != row.version
        or q.approved_version != row.approved_version
        or state.sequence != q.control_seq
        or row.state in {"archived", "direct", "transferred", "released", "completed"}
    ):
        fail("VERSION_CONFLICT", "计划状态已变化，请重新核对")
    if not row.approved_version:
        fail("NOT_APPROVED", "请先批准计划")
    spec = PlanSpec.model_validate(db.get(m.Revision, (row.id, row.approved_version)).spec)
    if spec.split_entry and q.control in {"pause_risk", "cancel_entry"}:
        fail("LEGACY_SPLIT", "旧拆票计划请分别核对各腿，不能使用单票暂停或取消")
    if q.rule_id is not None and q.control not in {"pause_add", "resume_add", "stop_add"}:
        fail("INVALID_ARGUMENT", "该操作不支持按规则控制")
    if q.control in {"pause_add", "resume_add", "stop_add"}:
        require_capability(db)
    now = now_ms()
    action = q.control
    updates = {}
    if action == "withdraw":
        service.ensure_mutable(db, acct)
        if row.approved_version == row.version or withdrawn(db, row) or state.facts.get("scope_version") == row.version:
            fail("VERSION_CONFLICT", "没有待批准的修订")
        updates["withdrawn"] = row.version
    elif action in {"pause_risk", "cancel_entry"}:
        if row.state not in {"active", "paused_entries", "approved"}:
            fail("PLAN_STOPPED", "当前无法暂停")
        if action == "cancel_entry":
            if not entry_preparation.prepared(db, row) or not spec.touch and db.scalar(
                select(m.Assignment.position_id).where(m.Assignment.plan_id == row.id).limit(1)
            ):
                fail("PLAN_HAS_EXPOSURE", "已成交，请改为管理持仓")
            updates["cancel_entry"] = row.approved_version
            if spec.touch:
                updates["cancel_attempt"] = state.sequence + 1
        only_entry = action == "cancel_entry" and spec.touch
        entry_commands = set()
        if only_entry:
            from .touch import state as entry_state
            batch = entry_state(db,row,spec.steps[0].id) or {}
            entry_commands = {p.get(key) for p in batch.get("parts", []) for key in ("cmd","modify")}
        else:
            row.state = "paused_entries"
            scale_engine.control(db, acct, row, spec, "pause_entries", now)
        commands = list(db.scalars(select(m.Command).where(m.Command.plan_id == row.id)))
        for cmd in commands:
            if only_entry and cmd.id not in entry_commands:
                continue
            if cmd.state == "accepted" and cmd.generation is None and adds_risk(cmd.payload):
                cmd.state, cmd.updated_at, cmd.result = (
                    "rejected",
                    now,
                    {"reason": "ENTRIES_PAUSED"},
                )
                service.event(
                    db, acct, "command_rejected", cmd.result, plan_id=row.id, command_id=cmd.id
                )
        if action == "cancel_entry" and (
            not any(
                c.state in ACTIVE
                or (c.version == row.approved_version and c.generation is not None)
                for c in commands
            )
            or (not spec.touch and confirmed_cancellation(db, acct, row, spec, commands))
        ):
            row.state = "expired"
            service.event(
                db,
                acct,
                "plan_expired",
                {"reason": "user_cancelled", "entry_cancelled": True},
                plan_id=row.id,
            )
    else:
        if row.state not in {"active", "paused_entries"} or not any(
            s.condition.scale for s in spec.steps
        ):
            fail("PLAN_STOPPED", "没有可调整的加仓规则")
        if q.rule_id:
            require_v2(db)
        scopes = dict(state.facts.get("add_rules", {}))
        if q.rule_id and sum(step.rule_id == q.rule_id and bool(step.condition.scale)
                             for step in spec.steps) != 1:
            fail("VERSION_CONFLICT", "加仓规则已变化")
        current = scopes.get(q.rule_id) if q.rule_id else state.facts.get("add")
        if q.rule_id and state.facts.get("add"):
            fail("PLAN_STOPPED", "请先核对整个计划的加仓状态")
        if current == "stop_add":
            fail("PLAN_STOPPED", "加仓已终止，须重新审阅")
        if action == "resume_add":
            from .domain import blockers

            service.ensure_mutable(db, acct)
            if (
                row.state != "active"
                or blockers(acct, now)
                or now >= spec.add_deadline
                or current != "pause_add"
            ):
                fail("NOT_READY", "请核实账户、管理权、暂停状态及加仓截止")
        scale_engine.control(
            db,
            acct,
            row,
            spec,
            "activate" if action == "resume_add" else "pause_entries",
            now,
            scope_only=True, rule_id=q.rule_id,
            exclude=set(scopes) if not q.rule_id and action == "resume_add" else set(),
        )
        if q.rule_id:
            if action == "resume_add":
                scopes.pop(q.rule_id)
            else:
                scopes[q.rule_id] = action
            updates["add_rules"] = scopes
        else:
            updates["add"] = None if action == "resume_add" else action
    record(db, row, **updates)
    service.event(
        db,
        acct,
        "plan_control",
        dict(
            control=action, rule_id=q.rule_id,
            version=row.approved_version,
            candidate=q.version,
            control_seq=state.sequence,
        ),
        plan_id=row.id,
    )
    db.flush()
    return service.plan_view(db, row)


def replacement(db, acct, row, spec):
    from .schemas import PlanSpec

    if (
        not workflow_allowed(acct, spec.touch)
        or row.state not in {"active", "approved", "paused_entries"}
        or not row.approved_version
        or row.approved_version >= row.version
        or withdrawn(db, row)
        or not entry_preparation.prepared(db, row)
    ):
        return False
    service.ensure_mutable(db, acct)
    old = PlanSpec.model_validate(db.get(m.Revision, (row.id, row.approved_version)).spec)
    watch = entry_preparation.prepared(db, row).value.get("watch_v1")
    if watch:
        if not old.touch or not spec.touch:
            return False
        before, after = old.steps[0].intent, spec.steps[0].intent
        if ((before.symbol, before.order_type, before.lots, old.entry_policy.parts)
                != (after.symbol, after.order_type, after.lots, spec.entry_policy.parts)):
            return False
    gate = db.get(m.PlanControl, row.id)
    if (
        any(entry_preparation.mode(s) not in {"signal", "capture", "pending"} for s in (spec, old))
        or (gate and gate.facts.get("cancel_entry") == row.approved_version)
        or db.scalar(
            select(m.Assignment.position_id).where(m.Assignment.plan_id == row.id).limit(1)
        )
        or db.scalar(select(m.Position.id).where(m.Position.source_plan_id == row.id).limit(1))
    ):
        return False
    state = db.get(m.ConditionState, (row.id, row.approved_version, old.steps[0].id))
    facts = state.evidence if state else {}
    if facts.get("pending_bar") is not None or facts.get("candidate"):
        return False
    commands = list(
        db.scalars(
            select(m.Command).where(
                m.Command.plan_id == row.id, m.Command.version == row.approved_version
            )
        )
    )
    if not commands:
        return (
            not any(
                facts.get(k)
                for k in (
                    "frozen_trigger",
                    "triggered",
                    "filled",
                    "consumed",
                    "ticket",
                    "entry_skipped",
                )
            )
            and facts.get("status") != "needs_review"
        )
    if row.state != "paused_entries" or (entry_preparation.mode(old) != "pending" and not rolling_entry(old.steps[0])):
        return False
    if watch:
        from .watch_policy import cancelled_batch
        return cancelled_batch(db, acct, row, old, commands)
    if len(commands) == 1:
        c = commands[0]
        return (
            c.state == "rejected"
            and c.generation is None
            and (c.result or {}).get("reason") == "ENTRIES_PAUSED"
        )
    return confirmed_cancellation(db, acct, row, old, commands)


def confirmed_cancellation(db, acct, row, spec, commands):
    """Only a matched, verified cancellation can retire the original ticket."""
    from .domain import ACTIVE, blockers

    if (
        (entry_preparation.mode(spec) != "pending" and not rolling_entry(spec.steps[0]))
        or any(c.state in ACTIVE for c in commands)
        or db.scalar(select(m.Position.id).where(m.Position.source_plan_id == row.id).limit(1))
    ):
        return False
    commands = [c for c in commands if c.version == row.approved_version]
    state = db.get(m.ConditionState, (row.id, row.approved_version, spec.steps[0].id))
    facts = state.evidence if state else {}
    if rolling_entry(spec.steps[0]):
        commands = [c for c in commands if not (c.payload["action"] == "modify"
                    and c.payload.get("price") and c.state=="succeeded")]
    if managed_pending(spec.steps[0]) and len(commands)>2:
        from .pending_entry import cancellation_matches
        from .reconciliation import inventory
        successors = {c.id for c in commands if c.state == "succeeded" and c.payload["action"] == "open"}
        replaced = {run.evidence.get("supersedes") for run in db.scalars(select(m.RuleRun).where(
            m.RuleRun.account_id == acct.id, m.RuleRun.plan_id == row.id,
            m.RuleRun.version == row.approved_version, m.RuleRun.command_id.in_(successors)))}
        commands = [c for c in commands if not (
            c.state == "expired" and c.generation is None and c.id in replaced
            and (c.result or {}).get("reason") == "SUPERSEDED_BEFORE_DISPATCH")]
        if inventory(commands,acct.snapshot)[3] or any(c.state!="succeeded" for c in commands):
            return False
        for opening in [c for c in commands if c.payload["action"]=="open"]:
            ticket=((opening.result or {}).get("order") or {}).get("ticket")
            if not ticket or ticket==facts.get("ticket"):
                continue
            matches=[c for c in commands if c.payload["action"]=="cancel" and c.payload.get("ticket")==ticket]
            if len(matches)!=1 or not cancellation_matches(opening,matches[0]):
                return False
            commands=[c for c in commands if c not in (opening,matches[0])]
    if len(commands) != 2 or not facts.get("confirmed") or facts.get("reason") != "entry_cancelled":
        return False
    if blockers(acct, now_ms()) or acct.snapshot.get("reconcile_next_snapshot"):
        return False
    pair = {c.payload["action"]: c for c in commands if c.state == "succeeded"}
    if set(pair) != {"open", "cancel"}:
        return False
    from .pending_entry import cancellation_matches
    from .reconciliation import inventory

    if not cancellation_matches(pair["open"], pair["cancel"]) or inventory(commands, acct.snapshot)[3]:
        return False
    ticket = facts.get("ticket")
    return bool(
        ticket
        and pair["cancel"].payload.get("ticket") == ticket
        and ((pair["open"].result or {}).get("order") or {}).get("ticket") == ticket
        and not any(o["ticket"] == ticket for o in acct.snapshot.get("orders", []))
        and not any(
            o["ticket"] == ticket and o["status"] == "closed"
            for o in acct.snapshot.get("history", [])
        )
    )


WORKFLOW_FORMAT = 14
MINIMUM_FORMAT_KEY = "oms.minimum_workflow_format"


def check_execution_format(db):
    """Fail before serving bridge traffic or taking over an execution lease."""
    from ..storage import Preference

    marker = db.get(Preference, MINIMUM_FORMAT_KEY)
    if marker is None:
        raise RuntimeError("OMS execution capability marker is missing")
    minimum = marker.value.get("minimum") if isinstance(marker.value, dict) else None
    if type(minimum) is not int or not 1 <= minimum <= WORKFLOW_FORMAT:
        raise RuntimeError("Unsupported OMS execution format")


def require_v2(db):
    require_format(db, 2)


def require_format(db, minimum):
    from ..storage import Preference

    require_capability(db, minimum=minimum)
    floor = db.get(Preference, MINIMUM_FORMAT_KEY, with_for_update=True, populate_existing=True)
    check_execution_format(db)
    if floor.value["minimum"] < minimum:
        floor.value = {"minimum": minimum}
        db.flush()


def require_capability(db, minimum=1):
    from .. import runtime_health
    from ..storage import Preference

    role = db.get(Preference, runtime_health.key("trading_management"))
    version = (role.value.get("watermark") or {}).get("workflow") if role else None
    if (
        type(version) is not int or not minimum <= version <= WORKFLOW_FORMAT
        or not 0
        <= now_ms() - (role.value.get("checked_at") or 0)
        < role.value.get("stale_after_ms", 15000)
    ):
        fail("CLIENT_UPDATE_REQUIRED", "等待支持当前计划格式的值守进程就绪")
