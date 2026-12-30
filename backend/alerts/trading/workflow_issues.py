"""Incident transitions run in the independent notification process."""

from decimal import Decimal

from sqlalchemy import select

from ..storage import Notification, Outbox, Preference, uid
from . import models as m
from .domain import ACTIVE, blockers, digest
from .service import event

UNKNOWN_MS = 60000
OFFLINE_MS = 120000
TITLES = {
    "attention": "计划需要处理",
    "gap_review": "值守中断，请核对期间的交易机会和执行记录",
    "unknown": "交易结果仍待核对",
    "offline": "值守连接中断",
    "missing_sl": "持仓缺少止损",
    "coverage": "实时分钟观测中断，当前柱止损等待恢复",
    "expiring": "持仓管理将在 24 小时内到期，请核对续管",
    "expired": "管理已到期，仍有持仓",
    "cancel": "挂单未撤销",
    "risk": "持仓风险超限",
    "fill_guard": "成交柱保护待核对",
}


def resolve_notice(db, ident, at):
    # Claim/delivery and acknowledgement lock the notification first.
    note = db.get(Notification, ident, with_for_update=True)
    if not note or note.kind != "trading" or note.payload.get("resolved_at"):
        return
    note.payload = dict(note.payload, resolved_at=at)
    task = db.scalar(select(Outbox).where(Outbox.notification_id == ident).with_for_update())
    if task and task.status in {"pending", "sending", "blocked"}:
        task.status = "cancelled"
        if not note.ack_at:
            note.status = "resolved"


def unresolved():
    # PostgreSQL INTEGER cannot hold a millisecond timestamp. Only nullness matters.
    return Notification.payload["resolved_at"].as_string().is_(None)


def scan(db, acct, at):
    key = "oms.issues." + acct.id
    row = db.get(Preference, key, with_for_update=True)
    prior = row.value if row else {}
    current = {}
    offline = bool(set(blockers(acct, at)) - {"ACCOUNT_DISABLED", "TRADING_ALLOWED"})
    orders = {o["ticket"]: o for o in acct.snapshot.get("orders", [])}
    supervising = set(db.scalars(select(m.Plan.id).where(m.Plan.account_id == acct.id, m.Plan.state == "active")))
    specs = dict(
        db.execute(
            select(m.Plan.id, m.Revision.spec)
            .join(
                m.Revision,
                (m.Plan.id == m.Revision.plan_id) & (m.Plan.approved_version == m.Revision.version),
            )
            .where(
                m.Plan.account_id == acct.id,
                m.Plan.state.in_(["active", "paused_entries", "expiring", "stopped", "expired"]),
            )
        ).all()
    )

    def observe(pid, subject, reason, *, command=None, since=None, deadline=None):
        identity = digest([pid, subject, reason])
        issue = dict(
            prior.get(identity)
            or dict(
                id=uid(),
                since=since if since is not None else at,
                reason=reason,
                plan=pid,
                subject=subject,
                command=command,
            )
        )
        current[identity] = issue
        delay = UNKNOWN_MS if reason == "unknown" else OFFLINE_MS if reason == "offline" else 0
        if reason == "coverage":
            delay = 30000
        if issue.get("notice") or (
            at - issue["since"] < delay and not (deadline and 0 < deadline - at <= 30000)
        ):
            return
        ident = uid()
        issue["notice"] = ident
        event(db, acct, "workflow_issue", issue, plan_id=pid, command_id=command)
        send = specs.get(pid, {}).get("notify_ntfy", False)
        if reason == "attention" and subject.split(":")[-1] in {
            "rejected", "entry_refused", "expired", "user_stopped", "user_cancelled", "stopped",
        }:
            send = False  # the original trading event already sends its own alert
        db.add(
            Notification(
                id=ident,
                kind="trading",
                signal_id=None,
                status="pending" if send else "recorded",
                payload=dict(
                    title=TITLES[reason],
                    message=f"计划 {pid[:8]} · 请核对原计划和券商记录。",
                    severity="critical"
                    if reason in {"unknown", "missing_sl", "risk"}
                    else "warning",
                    context=dict(
                        trading_account_id=acct.id,
                        plan_id=pid,
                        command_id=command,
                        incident_id=issue["id"],
                    ),
                ),
            )
        )
        db.flush()
        if send:
            db.add(Outbox(notification_id=ident))

    from ..storage import ObservedMinute, RealtimeMapping
    for pid, spec in specs.items():
        if pid not in supervising:
            continue
        for step in spec.get("steps", []):
            stop = step.get("initial_stop_v1") or {}
            binding = step.get("stop_source") or {}
            if stop.get("shift") != 0 or not binding.get("mapping_id"):
                continue
            if not spec.get("entry_deadline") or at >= spec["entry_deadline"]:
                continue
            mapping = db.get(RealtimeMapping, binding["mapping_id"])
            if not mapping or offline:
                continue
            symbol = step["intent"]["symbol"]
            quote = acct.snapshot.get("quotes", {}).get(symbol) or {}
            if not 0 <= at - quote.get("observed_at", 0) <= 15000:
                continue
            dataset = mapping.target_dataset_id
            if db.get(Preference, "display_capacity:" + dataset) or db.scalar(
                select(ObservedMinute.start).where(ObservedMinute.dataset_id == dataset,
                    ObservedMinute.observed_at.between(at-30000, at)).limit(1)) is None:
                observe(pid, symbol, "coverage")

    responsible = set()
    for cmd in db.scalars(
        select(m.Command).where(
            m.Command.account_id == acct.id,
            m.Command.state.in_(set(ACTIVE) | {"expired", "rejected"}),
        )
    ):
        if cmd.state in ACTIVE:
            responsible.add(cmd.plan_id)
        if cmd.state == "unknown" and (cmd.result or {}).get("protection_violations"):
            observe(cmd.plan_id, cmd.id, "risk", command=cmd.id)
        elif cmd.state == "unknown":
            observe(cmd.plan_id, cmd.id, "unknown", command=cmd.id, since=cmd.updated_at)
        ticket = cmd.payload.get("ticket")
        if (
            cmd.payload.get("action") == "cancel"
            and cmd.state in {"expired", "rejected"}
            and orders.get(ticket, {}).get("status") == "pending"
        ):
            observe(cmd.plan_id, ticket, "cancel", command=cmd.id)
    for pid, alias, facts in db.execute(
        select(m.Plan.id, m.ConditionState.step_id, m.ConditionState.evidence)
        .join(m.ConditionState, (m.Plan.id == m.ConditionState.plan_id)
              & (m.Plan.approved_version == m.ConditionState.version))
        .where(m.Plan.account_id == acct.id, m.Plan.id.in_(specs))
    ):
        guard = (facts.get("fill_guard") or {}).get("state") or {}
        if guard.get("status") == "needs_review" or facts.get("guard_waiting"):
            observe(pid, alias, "fill_guard", command=guard.get("protection_command_id"))
    for pid, pos in db.execute(
        select(m.Assignment.plan_id, m.Position)
        .join(m.Position, m.Position.id == m.Assignment.position_id)
        .where(
            m.Assignment.account_id == acct.id,
            m.Assignment.ended_at.is_(None),
            m.Position.status != "closed",
        )
    ):
        responsible.add(pid)
        expiry = specs.get(pid, {}).get("expires_at")
        if expiry and expiry <= at:
            observe(pid, pos.id, "expired")
        elif expiry and expiry - at <= 86400000:
            observe(pid, pos.id, "expiring")
        order = orders.get(pos.ticket)
        if (
            not offline
            and order
            and order["status"] == "position"
            and Decimal(order.get("sl") or "0") <= 0
        ):
            observe(pid, pos.id, "missing_sl")
    if offline:
        for pid in responsible | {
            pid for pid, spec in specs.items() if (spec.get("entry_deadline") or 0) > at
        }:
            spec = specs.get(pid, {})
            limit = min(
                (
                    v
                    for v in (spec.get(k) for k in ("entry_deadline", "add_deadline", "expires_at"))
                    if v and v > at
                ),
                default=None,
            )
            observe(pid, pid, "offline", deadline=limit)
    from .workflow import RECOVERABLE, read

    gap_key = "oms.watch_gaps." + acct.id
    stored = db.get(Preference, gap_key)
    previous = stored.value if stored else {}
    gaps = {}
    recovered = {}
    # The dedicated exposure checks above still cover disabled accounts.
    # Do not replay inactive accounts' terminal histories on each heartbeat.
    scope = None if acct.enabled else supervising | set(previous)
    items = read(db, acct, sample=at, plan_ids=scope) if scope is None or scope else ()
    for item in items:
        pid, w = item["id"], item["workflow"]
        phase = w["phase"]
        version = item["approved_version"]
        if not version:
            continue
        specs[pid] = item["approved_spec"] or {}
        gap = w["watch_gap"]
        if w["interruption"]:
            if (not gap or gap.get("recovered_at") or
                    (gap["reason"] in RECOVERABLE and w["interruption"] not in RECOVERABLE)):
                reason = gap["reason"] if gap and gap["reason"] not in RECOVERABLE else w["interruption"]
                gap = dict(id=uid(), version=version, reason=reason,
                           since=gap["since"] if gap else at)
        elif gap and not gap.get("recovered_at") and phase in {"gap_review", "interrupted"}:
            gap = dict(gap, recovered_at=at)
        if gap:
            gaps[pid] = gap
        elif (old_gap := previous.get(pid)) and old_gap["version"] == version and (
            old_gap["reason"] in RECOVERABLE and w["group"] in ("watching", "ended")
        ):
            recovered[pid] = old_gap
        if not acct.enabled and not gap:
            continue
        if w["group"] != "processing" or phase in {"unknown", "renewal", "candidate", "start"}:
            continue
        if phase == "interrupted" and not w["interruption"]:
            # Keep the original incident until the next evaluation. Do not
            # turn a short broker disconnect into a new attention alert.
            for identity, old in prior.items():
                if old["plan"] == pid and old["reason"] in {"offline", "attention", "gap_review"}:
                    current.setdefault(identity, old)
            continue
        if phase == "interrupted" and offline:
            if not any(i["plan"] == pid and i["reason"] == "offline" for i in current.values()):
                observe(pid, pid, "offline")
            continue
        if any(i["plan"] == pid and i["reason"] != "expiring" for i in current.values()):
            continue
        observe(pid, f"{version}:{phase}", "gap_review" if phase == "gap_review" else "attention")
    if gaps != previous:
        if stored:
            stored.value = gaps
        else:
            db.add(Preference(key=gap_key, value=gaps))

    for identity, old in prior.items():
        if identity in current:
            continue
        if offline and old["reason"] in {"missing_sl", "cancel"}:
            current[identity] = old
            continue
        if old.get("notice"):
            resolve_notice(db, old["notice"], at)
            event(
                db,
                acct,
                "workflow_recovered",
                dict(old, resolved_at=at, **(
                    {"gap": recovered.pop(old["plan"])}
                    if old["plan"] in recovered and old["reason"] in {"offline", "attention", "gap_review"}
                    else {}
                )),
                plan_id=old["plan"],
                command_id=old["command"],
            )
    # Short outages may recover before the alert delay expires.
    for pid, gap in recovered.items():
        reason = "offline" if gap["reason"] in {"BRIDGE_OFFLINE", "EA_ONLINE", "BROKER_ONLINE"} else "attention"
        event(db, acct, "workflow_recovered", dict(reason=reason, gap=gap, since=gap["since"], resolved_at=at),
              plan_id=pid, key="recovered:" + gap["id"])
    # A receipt can arrive before the very first scan. The initial warning
    # shares its id with the durable command_unknown event, not the escalation.
    warnings = (
        select(m.Event.id)
        .join(m.Command, m.Command.id == m.Event.command_id)
        .join(Notification, Notification.id == m.Event.id)
        .where(
            m.Event.account_id == acct.id,
            m.Command.account_id == acct.id,
            m.Event.kind == "command_unknown",
            m.Command.state.in_(["succeeded", "rejected"]),
            Notification.kind == "trading",
            unresolved(),
        )
    )
    for ident in db.scalars(warnings):
        resolve_notice(db, ident, at)
    if current != prior:
        if row:
            row.value = current
        else:
            db.add(Preference(key=key, value=current))


def inspect():
    from ..storage import now_ms, transaction

    with transaction() as db:
        ids = list(
            db.scalars(
                select(m.Account.id).where(m.Account.identity["environment"].as_string().in_(("demo", "live")))
            )
        )
    errors = []
    for ident in ids:
        try:
            with transaction() as db:
                scan(db, db.get(m.Account, ident), now_ms())
        except Exception as exc:
            errors.append(type(exc).__name__)
    if errors:
        raise RuntimeError("OMS inspection failed " + ",".join(errors))
