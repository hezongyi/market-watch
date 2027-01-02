"""Incident transitions run in the independent notification process."""

from collections import defaultdict
from decimal import Decimal

from sqlalchemy import select

from ..storage import Notification, Outbox, Preference, uid
from . import models as m
from .domain import ACTIVE, blockers, digest
from .service import event
from .workflow import GRACE_MS as OFFLINE_MS
from .workflow import touch_policy

UNKNOWN_MS = 60000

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


REMIND_MS = 30 * 60_000


def touch_notice(db, acct, plans, specs, title, message, *, key, reason, at, severity="warning", gaps=None):
    """One persisted notification per incident, with per-plan audit evidence."""
    from ..notification_transport import phone_reason

    event_key = "touch:" + digest(key)
    if db.scalar(select(m.Event.id).where(m.Event.account_id == acct.id, m.Event.source_key == event_key)):
        return
    ident = uid()
    external = any(specs.get(pid, {}).get("notify_ntfy", False) for pid in plans)
    unavailable = phone_reason(db) if external else "not_requested"
    for idx, pid in enumerate(plans):
        event(db, acct, "workflow_recovered" if reason == "touch_recovered" else "workflow_issue",
              dict(reason=reason, notice=ident, plans=plans, message=message, observed_at=at,
                   **({"gap": gaps[pid]} if gaps else {})),
              plan_id=pid, key=event_key if not idx else f"{event_key}:{idx}")
    db.add(Notification(id=ident, kind="trading", status="pending" if external and not unavailable else "recorded",
                        payload=dict(title=title, message=message, severity=severity,
                                     delivery_unavailable=unavailable,
                                     context=dict(trading_account_id=acct.id, plan_id=plans[0], plans=plans))))
    db.flush()
    if external and not unavailable:
        db.add(Outbox(notification_id=ident))
    return ident


def protection_notices(db, acct, workflow, specs, at):
    """Report only verified changes, once per newly reconciled set of tickets."""
    from .domain import verified_stop

    if (not (workflow.get("watch_grant") or workflow.get("watch_protection"))
            or not workflow.get("watch_reliable") or workflow.get("in_flight")
            or workflow.get("freshness") != "fresh"):
        return
    pid, version = workflow["plan_id"], workflow["approved_version"]
    edits = db.scalars(select(m.Command).where(
        m.Command.account_id == acct.id, m.Command.plan_id == pid, m.Command.version == version,
        m.Command.state == "succeeded").order_by(m.Command.updated_at, m.Command.id))
    changes = defaultdict(list)
    for cmd in edits:
        payload = cmd.payload
        if payload.get("action") != "modify" or payload.get("price"):
            continue
        result = cmd.result or {}
        order = result.get("order") or {}
        if (not result.get("broker_verified") or order.get("status") != "position"
                or not order.get("ticket") or order["ticket"] != payload.get("ticket")):
            continue
        if verified_stop(cmd) and Decimal(order["sl"]) == Decimal(order.get("open_price") or 0):
            changes["break_even"].append((cmd.id, order["ticket"], order["sl"]))
        elif payload.get("tp") is not None and Decimal(order.get("tp") or 0) == Decimal(payload["tp"]):
            changes["take_profit"].append((cmd.id, order["ticket"], payload["tp"]))
    for kind, items in changes.items():
        # The immutable per-command marker prevents a later fill from re-announcing siblings.
        keys = {ident: "watch-edit:" + digest([pid, version, ident]) for ident, _, _ in items}
        known = set(db.scalars(select(m.Event.source_key).where(
            m.Event.account_id == acct.id, m.Event.source_key.in_(keys.values()))))
        new = [item for item in items if keys[item[0]] not in known]
        if not new:
            continue
        title = "保本止损已核实" if kind == "break_even" else "止盈修改已核实"
        text = "、".join(f"#{ticket} {level}" for _, ticket, level in new)
        touch_notice(db, acct, [pid], specs, title, text, key=[pid, version, kind, new],
                     reason=kind, at=at, severity="info")
        for ident, ticket, _ in new:
            event(db, acct, "protection_notified", dict(ticket=ticket, version=version),
                  plan_id=pid, command_id=ident, key=keys[ident])
        db.flush()


def touch_fill_notices(db, acct, workflow, specs, at):
    """The broker snapshot is the boundary, not receipt ordering or chart touches."""
    progress = workflow["touch_progress"]
    watch = workflow.get("watch_grant")
    if not progress or workflow["freshness"] != "fresh" or (watch and not workflow["watch_reliable"]):
        return
    if not progress["triggered"] and not watch:
        return
    orders = progress["orders"]
    if workflow["in_flight"] or any(part["status"] == "active" for part in orders):
        return
    filled = sum(part["status"] in {"position", "closed"} for part in orders)
    pid = workflow["plan_id"]
    symbol = specs[pid]["steps"][0]["intent"]["symbol"]
    base = [pid, workflow["approved_version"]]
    if not filled:
        if (watch and not progress["triggered"] and len(orders) == progress["parts"]
                and len(workflow["watch_orders"]) == len(orders) and orders
                and all(part["status"] == "pending" for part in orders)):
            touch_notice(db, acct, [pid], specs, "首仓挂单已核实",
                         f"{symbol} 已挂 {len(orders)} 票 · {progress['pending']} 手",
                         key=[*base, "placed"], reason="touch_placed", at=at, severity="info")
        return
    amount = defaultdict(Decimal)
    for part in orders:
        amount[part["status"]] += Decimal(part["lots"])
    if watch:
        for status in ("pending", "unsent", "cancelled", "rejected", "unknown", "position"):
            amount[status] = Decimal(progress[status])
    summary = [f"{symbol} 成交 {filled}/{progress['parts']}，持仓 {workflow['remaining'] or '0'} 手"]
    if watch:
        summary[0] = f"{symbol} 已成 {progress['filled']} / {progress['planned']} 手，持仓 {workflow['remaining'] or '0'} 手"
    complete = filled == progress["parts"] and (not watch or Decimal(progress["filled"]) == Decimal(progress["planned"]))
    for status, text in (("pending", "仍挂在券商，可能继续成交"), ("unsent", "未派发"),
                         ("cancelled", "已撤销"), ("rejected", "被拒"), ("unknown", "结果待核对")):
        if amount[status]:
            summary.append(f"{amount[status]} 手{text}")
    remainder_key = [*base, "remainder"]
    if not workflow["positions"] and amount["pending"] and amount["closed"] and not amount["position"]:
        key, reason, title = remainder_key, "touch_remainder", "持仓已平，仍有挂单"
    elif amount["position"] and db.scalar(select(m.Event.id).where(
            m.Event.account_id == acct.id, m.Event.source_key == "touch:" + digest(remainder_key))):
        key, reason, title = [*base, "late", filled], "touch_late_fill", "余单已成交，请核对新持仓"
    elif watch and complete:
        key, reason, title = [*base, "filled"], "touch_filled", "首仓全部成交"
    elif not complete:
        key, reason, title = [*base, "partial"], "touch_partial", "入场部分成交"
    else:
        return
    if watch and reason == "touch_partial":
        key.append([filled, *(str(amount[k]) for k in ("pending","unsent","cancelled","rejected","unknown"))])
    touch_notice(db, acct, [pid], specs, title, "；".join(summary), key=key, reason=reason, at=at,
                 severity="info" if reason == "touch_filled" else "warning")


def reminder_due(issue, at):
    return not issue.get("notice") or at - issue.setdefault("sent_at", at) >= REMIND_MS


def touch_incidents(db, acct, groups, specs, prior, current, at):
    """Aggregate the same availability failure without conflating execution risks."""
    from ..storage import instant

    # Retain only the original recipients of a sent batch. Later outages start
    # their own grace period and can never inherit another plan's reminder.
    batches = defaultdict(dict)
    sent = {(issue["fault"], pid): identity for identity, issue in prior.items()
            if issue.get("fault") and issue.get("notice") for pid in issue["plans"]}
    for fault, members in groups.items():
        for pid, member in members.items():
            gap = member["watch_gap"]
            identity = sent.get((fault, pid))
            if identity and prior[identity].get("gap_ids", {}).get(pid, gap["id"]) != gap["id"]:
                identity = None
            if not identity and at - gap.get("alert_since", gap["since"]) < OFFLINE_MS:
                continue
            batches[fault, identity][pid] = member
    for (fault, identity), members in batches.items():
        plans = sorted(members)
        ids = {pid: m["watch_gap"]["id"] for pid, m in members.items()}
        identity = identity or digest(["touch", acct.id, fault, ids, at])
        since = min(m["watch_gap"].get("alert_since", m["watch_gap"]["since"]) for m in members.values())
        issue = dict(prior.get(identity) or dict(id=uid(), since=since, reason="offline", fault=fault))
        issue.update(plan=plans[0], plans=plans, since=since, gap_ids=ids)
        current[identity] = issue
        if at - issue["since"] < OFFLINE_MS or not reminder_due(issue, at):
            continue
        if issue.get("notice"):
            resolve_notice(db, issue["notice"], at)
        lines = []
        for pid in plans:
            progress = members[pid].get("touch_progress") or {}
            stamp = progress.get("last_confirmed_at") or progress.get("verified_at") or members[pid].get("last_evaluated_at")
            time = instant(stamp).strftime("%m-%d %H:%M UTC") if stamp else "尚未确认"
            prices = "、".join(f"#{part['ticket']} 价 {part.get('price') or '待核对'} 止损 {part.get('sl') or '待核对'}"
                              for part in progress.get("orders", []) if part.get("ticket") and part["status"] == "pending")
            symbol = specs[pid]["steps"][0]["intent"]["symbol"]
            lines.append(f"{symbol} {pid[:8]} · 上次核实 {time}" + (" · " + prices if prices else ""))
        lines.append("原挂单仍可能成交，请打开交易计划核对。")
        title = {"bridge": "连接中断，正在重连", "trading_management": "交易值守进程中断",
                 "market": "行情更新受阻", "target": "挂单目标更新超时"}[fault]
        issue["notice"] = touch_notice(db, acct, plans, specs, title, "\n".join(lines),
                                       key=[issue["id"], at], reason="offline", at=at)
        issue["sent_at"] = at


def touch_fault(reason):
    if reason == "TARGET_UPDATE_PENDING":
        return "target"
    if reason in {"trading_management", "CHECK_PENDING"}:
        return "trading_management"
    if reason in {"mt4_continuation", "QUOTE_STALE", "FX_QUOTE_STALE", "ANALYSIS_INPUT_PENDING"}:
        return "market"
    return "bridge"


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

    def observe(pid, subject, reason, *, command=None, since=None, deadline=None, quote_wait=False):
        identity = digest([pid, subject, reason])
        issue = dict(
            current.get(identity) or prior.get(identity)
            or dict(
                id=uid(),
                since=since if since is not None else at,
                reason=reason,
                plan=pid,
                subject=subject,
                command=command,
            )
        )
        if since is not None and reason == "offline":
            issue["since"] = min(issue["since"], since)
        current[identity] = issue
        delay = UNKNOWN_MS if reason == "unknown" else OFFLINE_MS if reason == "offline" else 0
        if reason == "coverage":
            delay = 30000
        if issue.get("notice"):
            if reason != "offline" or not reminder_due(issue, at):
                return
            resolve_notice(db, issue["notice"], at)
        elif at - issue["since"] < delay and not (deadline and 0 < deadline - at <= 30000):
            return
        issue["sent_at"] = at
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
                    title="值守等待行情更新" if quote_wait else TITLES[reason],
                    message=(f"计划 {pid[:8]} · 报价过期，系统将自动重试。若已开市，请检查行情来源。"
                             if quote_wait else f"计划 {pid[:8]} · 请核对原计划和券商记录。"),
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
            if not touch_policy(spec) and (not spec.get("entry_deadline") or at >= spec["entry_deadline"]):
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
        if guard.get("status") == "needs_review" or facts.get("guard_waiting") not in (None, "DEPENDENCY_PENDING"):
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
            pid for pid, spec in specs.items() if pid in supervising and (spec.get("entry_deadline") or 0) > at
        }:
            spec = specs.get(pid, {})
            if touch_policy(spec):
                continue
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
    # Before gap_ids, a batch could include a later plan that was never in
    # the actual notification. Migrate only recipients of that exact notice.
    legacy = set()
    prior = dict(prior)
    for identity, issue in prior.items():
        if (issue["reason"] != "offline" or not issue.get("notice")
                or "gap_ids" in issue or (not issue.get("fault") and "sent_at" in issue)):
            continue
        note = db.get(Notification, issue["notice"])
        context = note.payload.get("context", {}) if note else {}
        recipients = context.get("plans", [context.get("plan_id")])
        ids = {pid: previous[pid]["id"] for pid in recipients if pid in previous
               and previous[pid]["since"] <= issue.get("sent_at", note.created_at)}
        legacy.update(ids.values())
        if issue.get("fault"):
            prior[identity] = dict(issue, plans=list(ids), gap_ids=ids)
    gaps = {}
    recovered = {}
    resumed = set()
    touch_groups = defaultdict(dict)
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
        touch = touch_policy(specs[pid])
        if touch and phase == "unknown" and not any(i["plan"] == pid for i in current.values()):
            observe(pid, f"{version}:unknown", "attention")
        if touch and not offline and not acct.snapshot.get("reconcile_next_snapshot"):
            touch_fill_notices(db, acct, w, specs, at)
        if not offline and not acct.snapshot.get("reconcile_next_snapshot"):
            protection_notices(db, acct, w, specs, at)
        gap = w["watch_gap"]
        if gap and gap["id"] in legacy:
            gap = dict(gap, alerted=True)
        if w["interruption"]:
            if (gap and gap["reason"] == "QUOTE_STALE" and w["interruption"] != "QUOTE_STALE"
                    and w["interruption"] in RECOVERABLE):
                # A later closure cannot explain a bridge or worker outage.
                gap = dict(gap, reason=w["interruption"])
            if gap and gap["reason"] in RECOVERABLE and w["interruption"] in RECOVERABLE:
                gap = dict(gap)
                gap.pop("recovered_at", None)
            if (not gap or gap.get("recovered_at") or
                    (gap["reason"] in RECOVERABLE and w["interruption"] not in RECOVERABLE)):
                reason = gap["reason"] if gap and gap["reason"] not in RECOVERABLE else w["interruption"]
                gap = dict(id=uid(), version=version, reason=reason,
                           since=w["interruption_since"])
        elif gap and not gap.get("recovered_at") and phase in {"gap_review", "interrupted", "recovering", "reconnecting"}:
            gap = dict(gap, recovered_at=at)
        if gap:
            # Keep the evidence window intact. Only restart the alert clock after a closure.
            if gap.get("paused_for_close") and (w["interruption"] or w["reason_code"] != "MARKET_CLOSED"):
                gap = dict(gap, alert_since=at)
                gap.pop("paused_for_close")
            gaps[pid] = gap
        elif (old_gap := previous.get(pid)) and old_gap["version"] == version and (
            (old_gap["reason"] in RECOVERABLE or old_gap["reason"] in {"PENDING_ENTRY", "BROKER_ACTION_BLOCKED", "CAPTURE_EVIDENCE_GAP"}) and w["group"] in ("watching", "ended")
        ):
            recovered[pid] = dict(old_gap, alerted=True) if old_gap["id"] in legacy else old_gap
            if w["group"] == "watching" and w["running"]:
                resumed.add(pid)
        if (gap and gap["reason"] == "QUOTE_STALE" and not w["interruption"]
                and w["reason_code"] == "MARKET_CLOSED" and w["group"] == "watching"):
            gaps[pid] = dict(gap, paused_for_close=True)
            continue
        if touch and gap and gap["reason"] in RECOVERABLE:
            touch_groups[touch_fault(gap["reason"])][pid] = dict(w, watch_gap=gap)
            if phase in {"unstable", "recovering", "reconnecting"}:
                continue
        if not acct.enabled and not gap:
            continue
        if phase in {"unstable", "recovering", "reconnecting"} and gap and gap["reason"] in RECOVERABLE:
            observe(pid, pid, "offline", since=gap.get("alert_since", gap["since"]),
                    quote_wait=w["interruption"] in {"QUOTE_STALE", "FX_QUOTE_STALE"})
            continue
        if w["group"] != "processing" or phase in {"unknown", "renewal", "candidate", "start"}:
            continue
        if any(i["plan"] == pid and i["reason"] != "expiring" for i in current.values()):
            continue
        observe(pid, f"{version}:{phase}", "gap_review" if phase == "gap_review" else "attention")
    touch_incidents(db, acct, touch_groups, specs, prior, current, at)
    # A notification can cover multiple plans. Recovery belongs to each verified gap,
    # even when the original notification has been retired during a holiday.
    for issue in current.values():
        if issue["reason"] != "offline" or not issue.get("notice"):
            continue
        for pid in issue.get("plans", [issue["plan"]]):
            if pid in gaps and gaps[pid]["reason"] in RECOVERABLE:
                gaps[pid] = dict(gaps[pid], alerted=True)
    if gaps != previous:
        if stored:
            stored.value = gaps
        else:
            db.add(Preference(key=gap_key, value=gaps))

    for identity, old in prior.items():
        if identity in current:
            continue
        if offline and old["reason"] in {"missing_sl", "cancel", "gap_review", "attention"}:
            current[identity] = old
            continue
        if old["reason"] == "offline":
            if old.get("notice"):
                resolve_notice(db, old["notice"], at)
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
    cleared = sorted(pid for pid, gap in recovered.items() if pid in resumed and gap.get("alerted")
                     and specs.get(pid, {}).get("notify_ntfy"))
    if cleared:
        touch_notice(db, acct, cleared, specs, "值守已恢复",
                     "已重新核对 " + "、".join(pid[:8] for pid in cleared) + "，请查看交易记录。",
                     key=["recovered", *[recovered[pid]["id"] for pid in cleared]],
                     reason="touch_recovered", at=at, severity="info", gaps=recovered)
        for pid in cleared:
            recovered.pop(pid)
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
    if current != (row.value if row else {}):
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
