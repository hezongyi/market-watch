"""The transaction-only trading Interface. Never performs terminal/network IO."""

from datetime import datetime, time, timedelta, timezone
from decimal import ROUND_DOWN, Decimal

from sqlalchemy import case, exists, func, select

from ..capabilities.context import CapabilityError
from ..storage import now_ms, uid
from . import models as m
from .domain import ACTIVE, FRESH_MS, blockers, check_intent, digest, fail, order_hash
from .schemas import PlanSpec, StateQuery


def account(db, account_id, ctx=None, *, write=False, allow_unknown=False):
    # Keep broker-coupled operations serialized without blocking plan FK checks.
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy import text

        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": f"trading-account:{account_id}"})
    row = db.scalar(select(m.Account).where(m.Account.id == account_id).with_for_update(key_share=True)
                    .execution_options(populate_existing=True))
    return authorized(db, row, account_id, ctx, write=write, allow_unknown=allow_unknown)


def account_unlocked(db, account_id, ctx=None, *, write=False, allow_unknown=False):
    """Authorize access without serializing a database-only operation with bridge snapshots."""
    row = db.get(m.Account, account_id)
    return authorized(db, row, account_id, ctx, write=write, allow_unknown=allow_unknown)


def review_account(db, account_id, ctx):
    return authorized(db, db.get(m.Account, account_id), account_id, ctx, write=False, allow_unknown=False)


def review_history_accounts(db, account_id, account_ids, ctx):
    if account_ids:
        return review_archive_accounts(db, account_id, account_ids, ctx)
    return [review_account(db, account_id, ctx)]


def review_archive_accounts(db, account_id, account_ids, ctx):
    """Authorize a bounded archive-only account scope for combined history views."""
    ids = list(dict.fromkeys(account_ids or [account_id]))
    if not ids or len(ids) > 100 or account_id not in ids:
        fail("INVALID_ARGUMENT", "Invalid archived account scope")
    accounts = [review_account(db, ident, ctx) for ident in ids]
    if any(acct.identity["environment"] != "archived" for acct in accounts):
        fail("FORBIDDEN", "Combined history only supports archived accounts")
    currencies = {acct.identity.get("currency") for acct in accounts}
    if len(currencies) != 1:
        fail("INVALID_ARGUMENT", "Archived accounts must use the same currency")
    return accounts


def authorized(db, row, account_id, ctx, *, write, allow_unknown):
    if row is None:
        fail("NOT_FOUND", "Unknown trading account")
    if ctx is not None:
        grant = db.get(m.Grant, (ctx.agent_id, account_id))
        if not grant or (write and not grant.write):
            fail("FORBIDDEN", "Credential is not granted this account/action")
    if write and row.identity["environment"] == "archived":
        fail("FORBIDDEN", "Archived account is read-only")
    if write and not allow_unknown and db.scalar(select(m.Command.id).where(m.Command.account_id == account_id,
                                                     m.Command.state == "unknown")):
        fail("RESULT_UNKNOWN", "Account mutations are frozen until the broker result is verified")
    if row.identity["environment"] not in {"demo", "live", "archived"}:
        fail("UNSUPPORTED_ACCOUNT", "Unsupported MT4 account environment")
    return row


def ensure_mutable(db, acct):
    if db.scalar(select(m.Command.id).where(m.Command.account_id == acct.id, m.Command.state == "unknown")):
        fail("RESULT_UNKNOWN", "Account mutations are frozen until the broker result is verified")


def event(db, acct, kind, payload, *, plan_id=None, command_id=None, key=None, occurred_at=None):
    key = key or uid()
    if db.scalar(select(m.Event.id).where(m.Event.account_id == acct.id, m.Event.source_key == key)):
        return
    if kind in {"plan_approved","plan_applied","plan_control","handoff_completed","command_succeeded","command_rejected","command_unknown"}:
        from ..publication_wakeup import OMS_CHANNEL, notify
        notify(db, OMS_CHANNEL, acct.id)
    ident = uid()
    db.add(m.Event(id=ident, account_id=acct.id, source_key=key, plan_id=plan_id, command_id=command_id,
                   kind=kind, payload=payload, occurred_at=occurred_at))
    from .order_links import record_event

    record_event(db, acct, event_id=ident, kind=kind, payload=payload,
                 plan_id=plan_id, command_id=command_id)
    results = {"handoff_completed": "模拟持仓已转交", "plan_completed": "模拟计划已平仓", "broker_entry_filled": "模拟挂单已成交",
               "plan_expired": "模拟计划已到期", "capture_protected": "模拟持仓保护已确认"}
    results["market_rule_recovered"] = "行情已恢复，计划已重新评估"
    if kind in results or kind in {"protection_missed", "market_rule_blocked", "command_succeeded", "command_rejected", "command_unknown", "management_blocked", "protection_changed", "broker_action_blocked"}:
        from ..storage import Notification, Outbox
        labels = {**results, "protection_missed": "一次保护已过执行期限，请核对原止损",
                  "market_rule_blocked": "行情缺口影响计划，请核对值守记录", "command_succeeded": "券商已确认模拟交易", "command_rejected": "模拟交易已拒绝",
                  "command_unknown": "模拟交易结果未知，请用 MT4 核对", "management_blocked": "模拟计划管理已停止",
                  "protection_changed": "券商保护与计划不一致，已暂停新增入场",
                  "broker_action_blocked": "计划的券商操作受阻，请核对持仓或挂单"}
        plan_row = db.get(m.Plan, plan_id) if plan_id else None
        revision = db.get(m.Revision, (plan_id, plan_row.approved_version)) if plan_row and plan_row.approved_version else None
        from .watch_policy import is_protection_version
        protection = bool(plan_row and is_protection_version(db, plan_row))
        if protection and kind == "command_succeeded" and command_id:
            command = db.get(m.Command, command_id)
            if command and command.payload.get("action") == "modify" and not command.payload.get("price"):
                return
        if revision and revision.spec.get("entry_policy") and kind in {"command_succeeded", "broker_entry_filled"}:
            from .entry_preparation import prepared
            grant = prepared(db, plan_row)
            if grant and grant.value.get("watch_v1"):
                # Keep every underlying event. Group success messages after reconciliation.
                command = db.get(m.Command, command_id) if command_id else None
                if kind == "broker_entry_filled" or (command and (
                        command.payload.get("action") == "open" or
                        (command.payload.get("action") == "modify" and command.payload.get("price")))):
                    return
                if command and command.payload.get("action") == "modify":
                    return
        if kind == "command_succeeded" and revision and any(
                s["condition"].get("capture") for s in revision.spec["steps"] if s.get("condition")):
            command = db.get(m.Command, command_id)
            if command and command.payload.get("order_type") != "sell":
                return
        if kind == "management_blocked" and revision and (revision.spec.get("entry_policy") or protection) and plan_row.state == "active":
            labels[kind] = "模拟计划规则受阻，其他值守继续"
        if kind == "broker_action_blocked" and payload.get("action") == "withdraw_pending":
            labels[kind] = "已核实风险超限，正在撤销首仓挂单，请核对结果"
        if kind == "management_blocked" and plan_row and plan_row.state == "paused_entries":
            labels[kind] = "模拟计划已暂停入场，请核对依据"
        note = Notification(id=ident, kind="trading", signal_id=None, status="pending" if
            revision and revision.spec.get("notify_ntfy", False) else "recorded", payload={
                "title": labels[kind] if acct.identity["environment"] == "demo" else labels[kind].replace("模拟", "实盘"), "message": ((payload.get("message") or "") + " 请打开交易记录核对。确认收到通知不会批准或执行交易。").strip(),
                "context": {"trading_account_id": acct.id, "plan_id": plan_id, "command_id": command_id,
                            "trading_event_id": ident}, "severity": "info" if kind in results or kind == "command_succeeded" else "warning"})
        db.add(note)
        db.flush()
        if note.status == "pending":
            db.add(Outbox(notification_id=note.id))



def command_view(row):
    return {k: getattr(row, k) for k in ("id", "account_id", "request_id", "plan_id", "version",
            "step_id", "payload", "state", "expires_at", "updated_at", "result")}


def visible_accounts(db, ctx):
    return db.scalars(select(m.Account).join(m.Grant).where(
        m.Grant.agent_id == ctx.agent_id).order_by(m.Account.id)).all()


def account_summary(acct):
    return {"id": acct.id, "enabled": acct.enabled,
            "identity": {**acct.identity, "login": "••••" + acct.identity["login"][-3:]}}


DIRECT_LIMITS = {
    "EURUSD": ("0.00030", "0.00020"),
    "XAUUSD": ("1.50", "1.00"),
    "USDCAD": ("0.00035", "0.00020"),
    "BTCUSD": ("75", "50"),
}


def _direct_day(at):
    current = datetime.fromtimestamp(at / 1000, timezone.utc)
    start = datetime.combine(current.date(), time.min, timezone.utc)
    return int(start.timestamp() * 1000), int((start + timedelta(days=1)).timestamp() * 1000)


def direct_entry_info(db, acct, at=None, *, include_exposure=False):
    from ..config import settings

    at = at or now_ms()
    start, end = _direct_day(at)
    commands = list(db.scalars(select(m.Command).join(m.Plan, m.Plan.id == m.Command.plan_id)
        .where(m.Plan.account_id == acct.id, m.Plan.state == "direct",
               m.Command.updated_at >= start, m.Command.updated_at < end)))
    commands = [c for c in commands if c.payload.get("action") == "open"]
    used = len({c.plan_id for c in commands})
    limit = settings.direct_entry_daily_limit
    current_risk = None
    risk_known = bool(include_exposure and acct.snapshot.get("complete") and acct.snapshot.get("orders") is not None
                      and acct.snapshot.get("instruments") and acct.observed_at
                      and 0 <= at - acct.observed_at <= FRESH_MS
                      and 0 <= at - acct.snapshot.get("captured_at", 0) <= FRESH_MS)
    if risk_known:
        try:
            from .group_risk import exposure
            current_risk, _ = exposure(acct, set(), at)
            from .touch import reserved
            current_risk += reserved(db,acct)
        except CapabilityError:
            risk_known = False
    result = {"enabled": limit > 0, "risk_usd": settings.direct_entry_risk_usd,
            "account_risk_usd": settings.direct_entry_account_risk_usd,
            "daily_limit": limit, "used": used, "remaining": max(0, limit - used),
            "reset_at": end}
    if include_exposure:
        result["current_risk_usd"] = format(current_risk, "f") if risk_known else None
        from .opening_policy import commission_rate
        from .ticket_terms import minimum, remaining_slots
        result["remaining_slots"]=remaining_slots(db,acct)
        result["fees"]={r["symbol"]:dict(minimum=format(minimum(acct,r["symbol"]),"f"),
                per_lot=format(commission_rate(acct,r["symbol"]),"f"))
                for r in acct.snapshot.get("instruments",[]) if r["symbol"] in DIRECT_LIMITS}
    return result


def direct_open_state(db, acct, request_key=None, *, quote_expired=False):
    """Read the execution snapshot and the current receipt for this opening request."""
    from .commands import blocking

    at = now_ms()
    snap = acct.snapshot
    instruments = [rule for rule in snap.get("instruments", []) if rule["symbol"] in DIRECT_LIMITS]
    from .direct_parts import view as direct_view
    from .market_basis import shortcuts
    quotes = {symbol: quote for symbol, quote in snap.get("quotes", {}).items() if symbol in DIRECT_LIMITS}
    references = shortcuts(db, acct, set(quotes), at)
    command = None
    if request_key:
        command = db.scalar(select(m.Command).join(m.Plan, m.Plan.id == m.Command.plan_id).where(
            m.Command.account_id == acct.id, m.Plan.state == "direct",
            m.Command.request_id == f"direct:{digest([request_key])[:40]}"))
    blocked = blockers(acct, at)
    if blocking(db, acct.id):
        blocked.append("COMMAND_PENDING")
    if snap.get("reconcile_next_snapshot"):
        blocked.append("DEPENDENCY_PENDING")
    if snap.get("protection_conflicts"):
        blocked.append("PROTECTION_CHANGED")
    return {
        "snapshot": {"instruments": instruments, "quotes": quotes, "references": references,
                     "usd_chf_quote": snap.get("usd_chf_quote"), "free_margin": snap.get("free_margin"),
                     "captured_at": snap.get("captured_at"), "ea_online": snap.get("ea_online"),
                     "broker_online": snap.get("broker_online")},
        "enabled": acct.enabled,
        "observed_at": acct.observed_at,
        "direct_entry": direct_entry_info(db, acct, at, include_exposure=True),
        "limits": {symbol: {"spread": spread, "deviation": deviation}
                   for symbol, (spread, deviation) in DIRECT_LIMITS.items()},
        "blockers": blocked, "command": direct_view(db,acct,command) if command else None,
        "request_not_accepted": quote_expired and command is None,
    }


def direct_open(db, acct, q):
    """One market open execution with a USD risk budget and a daily cap."""
    from ..config import settings
    from .money import usd_tick_value
    from .supervision import require_runtime

    ensure_mutable(db, acct)
    at = now_ms()
    info = direct_entry_info(db, acct, at)
    if not info["enabled"]:
        fail("DIRECT_OPEN_DISABLED", "市价开仓入口已关闭")
    if info["remaining"] <= 0:
        fail("DIRECT_OPEN_LIMIT", "今日市价开仓次数已用完")
    risk_usd = Decimal(q.risk_usd or settings.direct_entry_risk_usd)
    account_limit = Decimal(settings.direct_entry_account_risk_usd)
    if risk_usd <= 0 or account_limit <= 0:
        fail("DIRECT_OPEN_DISABLED", "市价开仓风险配置无效")
    if risk_usd > account_limit:
        fail("RISK_LIMIT", "允许亏损不能超过账户单笔风险上限")
    quote = acct.snapshot.get("quotes", {}).get(q.symbol)
    rule = next((r for r in acct.snapshot.get("instruments", []) if r["symbol"] == q.symbol), None)
    if not rule or not quote or not 0 <= at - quote.get("observed_at", 0) <= FRESH_MS:
        fail("QUOTE_STALE", "等待最新执行报价")
    if rule["version"] is None or not rule.get("trade_allowed"):
        fail("INSTRUMENT_CHANGED", "交易合约不可用")
    sign = 1 if q.order_type == "buy" else -1
    max_spread, max_deviation = DIRECT_LIMITS[q.symbol]
    price = Decimal(quote["ask" if sign == 1 else "bid"])
    if q.review:
        if not 0 <= at - q.review.observed_at < FRESH_MS:
            fail("QUOTE_STALE", "提交时的报价已到期，请核对新报价")
        if q.review.rule_version != rule["version"]:
            fail("INSTRUMENT_CHANGED", "券商合约规则已更新，请重新核对")
        reference = Decimal(q.review.price)
        if abs(price - reference) > Decimal(max_deviation):
            fail("DEVIATION_LIMIT", "提交时的报价偏差超限，请核对新报价")
        price = reference
    stop = Decimal(q.sl)
    tp = Decimal(q.tp) if q.tp is not None else None
    tick = Decimal(rule["tick_size"])
    for label, value in (("sl", stop), ("tp", tp)):
        if value is None:
            continue
        gap = sign * (price - value) if label == "sl" else sign * (value - price)
        if gap <= 0:
            fail("PROTECTION_DISTANCE", "止损止盈方向错误")
    deviation = Decimal(max_deviation)
    adverse = price + sign * deviation
    distance = sign * (adverse - stop)
    if distance <= 0:
        fail("PROTECTION_DISTANCE", "止损价必须位于入场风险侧")
    unit = distance / tick * usd_tick_value(acct, rule, at)
    step = Decimal(rule["lot_step"])
    cap = min(Decimal(rule["lot_max"]), Decimal(q.review.lots)) if q.review else Decimal(rule["lot_max"])
    from .group_risk import exposure
    total, _ = exposure(acct, set(), at)
    from .touch import reserved
    total += reserved(db,acct)
    available = min(risk_usd, account_limit - total)
    if available < unit * Decimal(rule["lot_min"]) and available < risk_usd:
        fail("ACCOUNT_RISK_LIMIT", "剩余风险额度不足最小手数")
    lots = (min(available / unit, cap) / step).to_integral_value(rounding=ROUND_DOWN) * step
    if lots < Decimal(rule["lot_min"]):
        fail("SHARE_UNEXECUTABLE", "允许亏损不足以覆盖最小手数")
    from .money import usd_rate
    from .opening_policy import commission_rate
    from .ticket_terms import capacity, minimum, size_with_fees
    from .touch import allocate
    parts = q.entry_policy.parts if q.entry_policy else 1
    rate = commission_rate(acct,q.symbol)
    if rate:
        rate *= usd_rate(acct,at)
    lots,budget=size_with_fees(acct,rule,parts,lots,unit,rate,available,at,dynamic=True)
    if q.review and (minimum(acct,q.symbol) or rate or q.entry_policy) and Decimal(q.review.lots)!=lots:
        fail("REVIEW_CHANGED","含逐票费用后可用手数变化，请重新确认")
    capacity(db,acct,len(allocate(lots,parts,rule)))
    payload = {
        "action": "open", "symbol": q.symbol, "rule_version": rule["version"],
        "order_type": q.order_type, "lots": format(lots, "f"),
        "price": format(price, "f"), "sl": format(stop, "f"),
        "max_spread": max_spread, "max_deviation": max_deviation,
        "max_loss_usd": format(risk_usd, "f"),
    }
    if tp is not None:
        payload["tp"] = format(tp, "f")
    check_intent(acct, payload, at, risk_limit=account_limit)
    if lots * unit > risk_usd:
        fail("RISK_LIMIT", "市价开仓风险超过允许亏损")
    if total + lots * unit > account_limit:
        fail("ACCOUNT_RISK_LIMIT", "市价开仓后累计风险超过账户上限")
    spec_body = {
        "title": f"市价开仓 · {q.symbol}", "expires_at": at + 60_000,
        "max_account_risk_usd": format(account_limit, "f"),
        "steps": [{"id": "entry", "intent": payload}],
    }
    spec = PlanSpec.model_validate(spec_body).model_dump(mode="json", exclude_unset=True, exclude_none=True)
    require_runtime(db, spec, acct.id)
    plan = m.Plan(id=uid(), account_id=acct.id, version=1, approved_version=1, state="direct")
    db.add(plan)
    revision = m.Revision(plan_id=plan.id, version=1, account_id=acct.id, spec=spec,
                          digest=digest(spec), created_at=at, approved_at=at)
    db.add(revision)
    db.flush()
    if q.entry_policy and q.entry_policy.parts>1:
        from .direct_parts import begin
        return begin(db,acct,plan,PlanSpec.model_validate(spec),q,rule,at,budget)
    from .schemas import SubmitCommand
    command = submit_command(db, acct, SubmitCommand(account_id=acct.id, plan_id=plan.id,
        version=1, step_id="entry",
        idempotency_key=f"direct:{digest([q.idempotency_key])[:40]}"))
    return command_view(db.get(m.Command, command["id"]))


def projections(db, ctx, account_id=None):
    from .equity import view

    fields = ("captured_at", "ea_online", "broker_online", "trading_allowed", "complete", "errors")
    if account_id is not None:
        fields += ("equity", "balance", "free_margin", "equity_risk", "orders", "quotes", "instruments")
    first = select(func.min(m.ArchiveOrder.opened)).where(m.ArchiveOrder.account_id == m.Account.id).scalar_subquery()
    unknown = select(m.Command.id).where(m.Command.account_id == m.Account.id, m.Command.state == "unknown").exists()
    query = select(m.Account.id, m.Account.identity, m.Account.enabled, m.Account.observed_at, m.Account.generation,
                   first, unknown, *(m.Account.snapshot[k] for k in fields)).join_from(m.Account, m.Grant).where(
                       m.Grant.agent_id == ctx.agent_id).order_by(m.Account.id)
    if account_id is not None:
        query = query.where(m.Account.id == account_id)
    items = []
    rows = db.execute(query).all()
    at = now_ms()
    for ident, identity, enabled, observed, generation, opened, uncertain, *values in rows:
        snap = {k: v for k, v in zip(fields, values) if v is not None}
        acct = m.Account(id=ident, identity=identity, enabled=enabled, observed_at=observed, snapshot=snap)
        item = {**account_summary(acct), "display_login": identity["login"], "generation": generation,
                "observed_at": observed, "blockers": blockers(acct, at) + (["RESULT_UNKNOWN"] if uncertain else []),
                "archive_first_year": int(opened[:4]) if opened and identity["environment"] == "archived" else None,
                "snapshot": {**{k: v for k, v in snap.items() if k not in
                             {"errors", "orders", "quotes", "instruments", "equity_risk"}}, "orders": []}, "plans": []}
        if account_id is not None:
            item["equity_risk"] = view(acct, at)
        items.append(item)
    if account_id is not None and not items:
        fail("FORBIDDEN", "Account unavailable")
    return items


def set_execution(db, acct, q, *, require_ready=True):
    if q.environment != acct.identity["environment"]:
        fail("IDENTITY_MISMATCH", "Account environment changed")
    if acct.enabled and q.enabled:
        return account_summary(acct)
    if q.enabled:
        ensure_mutable(db, acct)
        causes = set(blockers(acct, now_ms())) - {"ACCOUNT_DISABLED"}
        if causes and require_ready:
            fail("NOT_READY", ", ".join(sorted(causes)))
    for cmd in db.scalars(select(m.Command).where(m.Command.account_id == acct.id,
                                                   m.Command.state == "accepted")):
        cmd.state, cmd.updated_at = "rejected", now_ms()
        cmd.result = {"reason": "account_execution_disabled"}
        event(db, acct, "command_rejected", cmd.result, plan_id=cmd.plan_id, command_id=cmd.id)
    from .entry_preparation import prepared

    for row in db.scalars(select(m.Plan).where(m.Plan.account_id == acct.id, m.Plan.state.in_(
            {"approved", "active", "paused_entries", "expiring"}))):
        if q.enabled and prepared(db, row) and not db.scalar(select(m.Command.id).where(
                m.Command.plan_id == row.id).limit(1)):
            continue
        row.state = "stopped"
        from .workflow_actions import advance_if_tracked
        advance_if_tracked(db, row)
        event(db, acct, "plan_control", {"control": "stop_management", "reason": "account_execution_disabled"},
              plan_id=row.id)
    acct.enabled = q.enabled
    event(db, acct, "execution_enabled" if q.enabled else "execution_disabled", {})
    return account_summary(acct)


def check_terminal(db, acct, revision, symbol):
    from ..market_contracts import DatasetIdentity
    from ..storage import MarketDataset, RealtimeMapping
    from .market_binding import belongs, candidates, selected

    target = db.get(MarketDataset, db.get(RealtimeMapping, revision.mapping_id).target_dataset_id)
    if target.identity["source"] == "mt4":
        identity = DatasetIdentity.model_validate(target.identity)
        if target.id != identity.key or not belongs(acct.id, acct.identity, symbol, identity):
            fail("SOURCE_BINDING_CHANGED", "MT4 行情来源与执行账户不一致")
        choice = selected(db, acct, symbol, ready=False)
        if not choice or choice[0].id != revision.id:
            fail("SOURCE_BINDING_CHANGED", "请选择该账户已确认的行情版本")
    elif next(candidates(db, acct, symbol, ready=False), None):
        fail("SOURCE_BINDING_CHANGED", "请刷新并使用执行账户的 MT4 行情")


def capture_sources(db, symbols, *, calendars=("ny17", "utc")):
    from ..storage import CompositeRevision, Instrument, MarketComposite

    rows = db.execute(select(Instrument.symbol, CompositeRevision).select_from(MarketComposite)
                      .join(Instrument, Instrument.id == MarketComposite.instrument_id)
                      .join(CompositeRevision, CompositeRevision.id == MarketComposite.active_revision_id))
    result = {}
    for symbol, rev in rows:
        key = symbol.replace("_", "").replace("/", "")
        from ..storage import MarketDataset, RealtimeMapping
        target = db.get(MarketDataset, db.get(RealtimeMapping, rev.mapping_id).target_dataset_id)
        if target.identity["source"] == "mt4":
            continue
        if key in symbols and rev.rules.get("aggregation_calendar") in calendars:
            result.setdefault(key, []).append({"composite_id": rev.composite_id, "revision_id": rev.id,
                                               "calendar": rev.rules["aggregation_calendar"]})
    return {k: v[0] for k, v in result.items() if len(v) == 1}


def watch_health(db, acct):
    from .. import notification_transport, runtime_health
    from .session_exceptions import market_health

    worker, delivery = runtime_health.summary(db, ("trading_management", "notification_delivery"))
    mark = worker.get("watermark") or {}
    last = (mark.get("last_ok") or {}).get(acct.id)
    from ..storage import Notification
    reason = notification_transport.phone_reason(db)
    last_delivery = db.scalar(select(Notification.status).where(
        Notification.kind.in_(("trading", "test")),
        Notification.status.in_(("server_accepted", "delivery_error")),
        (Notification.kind == "test") | (Notification.payload["context"]["trading_account_id"].as_string() == acct.id)
    ).order_by(Notification.created_at.desc()).limit(1))
    if not reason and last_delivery == "delivery_error":
        reason = "delivery_error"
    if not reason and delivery.get("state") not in {"idle", "running", "ok"}:
        reason = "delivery_unverified"
    return dict(worker=last if acct.id in mark.get("healthy", []) and worker.get("state") != "stale" else None,
                notifications=reason or "configured", checked_at=delivery.get("checked_at"),
                market=market_health(db, acct, now_ms()))


def state(db, acct, query=None, *, workflow_view=False):
    query = query or StateQuery(account_id=acct.id)
    snap = dict(acct.snapshot)
    from .equity import view as equity_view
    for key in ("identity", "cash_operations", "broker_clock", "equity_risk", "opening_tapes", "opening_agent_v2", "last_verified_quotes", "broker_sessions","broker_halts","opening_fee_rates"):
        snap.pop(key, None)
    all_orders = snap.get("orders", [])
    all_history = snap.get("history", [])
    snap["orders"] = [{**o, "expected_order_hash": order_hash(o)} for o in all_orders[query.order_offset:query.order_offset + 200]]
    from .positions import enrich_orders
    enrich_orders(db, acct, snap["orders"])
    snap["history"] = all_history[query.history_offset:query.history_offset + 50]
    page = {"orders_total": len(all_orders),
            "positions_total":sum(o["status"]=="position" for o in all_orders),
            "pending_total":sum(o["status"]=="pending" for o in all_orders), "history_total": len(all_history),
            "next_order_offset": query.order_offset + 200 if len(all_orders) > query.order_offset + 200 else None,
            "next_history_offset": query.history_offset + 50 if len(all_history) > query.history_offset + 50 else None}
    if workflow_view and not query.plan_offset:
        from .workflow import page as summary_page
        plan_data = summary_page(db, acct)
        plan_data["page"]["next_plan_offset"] = None
    else:
        plan_data = plan_page(db, acct, query.plan_offset)
    page.update(plan_data["page"])
    plans = plan_data["plans"]
    blocked = blockers(acct, now_ms())
    unresolved=list(db.scalars(select(m.Command).where(m.Command.account_id==acct.id,
        m.Command.state=="unknown").order_by(m.Command.updated_at)))
    if unresolved:
        blocked.append("RESULT_UNKNOWN")
    first_order = db.scalar(select(func.min(m.ArchiveOrder.opened)).where(
        m.ArchiveOrder.account_id == acct.id)) if acct.identity["environment"] == "archived" else None
    symbols = {i["symbol"] for i in snap.get("instruments", [])}
    sources = capture_sources(db, symbols) if symbols else {}
    exit_sources = capture_sources(db, symbols, calendars=("ny17", "utc0")) if symbols else {}
    if symbols:
        from ..mt4_continuation import sources as mt4_sources
        terminal_sources = mt4_sources(db, acct, ready=False)
        from .market_binding import candidates
        for symbol in symbols - terminal_sources.keys():
            if symbol in {"EURUSD", "USDCAD", "XAUUSD"} and next(candidates(db, acct, symbol, ready=False), None):
                sources.pop(symbol, None)
                exit_sources.pop(symbol, None)
        sources.update(terminal_sources)
        exit_sources.update(terminal_sources)
    if any(i["symbol"] == "BTCUSD" and i.get("usd_contract_size") for i in snap.get("instruments", [])):
        from . import btc_feed

        btc = btc_feed.source(db, acct)
        if btc:
            sources["BTCUSD"] = btc
    from .boundaries import catalog
    from .entry_signal import indicators
    from .pending_capabilities import report
    from .workflow_actions import require_capability
    try:
        require_capability(db)
        from .watch_policy import workflow_allowed
        continuous = workflow_allowed(acct, True)
    except CapabilityError:
        continuous = False
    from .touch import enabled
    from .validation_stamp import validation_guard
    from .watch_policy import enabled as watch_enabled
    return {**account_summary(acct), "validation_guard": validation_guard(db, acct), "watch_v1": watch_enabled(acct), **({"watch_health": watch_health(db, acct)} if watch_enabled(acct) else {}), "touch_entry_v1": enabled(acct), "until_flat_available": continuous, "trend_pending": report(acct, now_ms(), exit_sources), "candle_stop_v1": acct.identity["environment"]=="demo", "entry_editor_v1": True, "opening_editor_v2": True, "stop_indicators":catalog(db,acct,exit_sources), "entry_indicators": indicators(db, acct, exit_sources), "capture_sources": sources, "exit_sources": exit_sources,
            "archive_first_year": int(first_order[:4]) if first_order else None,
            "unknown_commands":[dict(id=c.id,plan_id=c.plan_id,symbol=c.payload.get("symbol")) for c in unresolved],
            "direct_entry": direct_entry_info(db, acct),
            "observed_at": acct.observed_at,
            "blockers": blocked, "snapshot": snap, "generation": acct.generation, "sequence": acct.sequence,
            "equity_risk": equity_view(acct, now_ms()), "page": page, "plans": plans}


def plan_page(db, acct, offset=0):
    """Read a bounded plan page without fetching or deriving the broker snapshot."""
    total = db.scalar(select(func.count()).select_from(m.Plan).where(
        m.Plan.account_id == acct.id, m.Plan.state.not_in(("direct", "archived"))))
    rejected_entry = exists(select(m.Command.id).where(
        m.Command.plan_id == m.Plan.id,
        m.Command.state == "rejected",
        m.Command.payload["action"].as_string() == "open",
    ))
    plan_priority = case(
        (rejected_entry, -1),
        (m.Plan.state.in_(("active", "expiring")), 0),
        (m.Plan.state == "paused_entries", 1),
        (m.Plan.state.in_(("approved", "draft")), 2),
        else_=3,
    )
    rows = list(db.scalars(select(m.Plan).where(m.Plan.account_id == acct.id,
        m.Plan.state.not_in(("direct", "archived")))
        .order_by(plan_priority, m.Plan.id).offset(offset).limit(21)))
    next_offset = offset + 20 if len(rows) > 20 else None
    page = {"plans_total": total, "next_plan_offset": next_offset}
    if total > 20 or offset:
        from .supervision import watching_total
        page["watching_total"] = watching_total(db, acct.id)
    return {"page": page, "plans": [plan_view(db, row, with_broker_review=False) for row in rows[:20]]}


def plan(db, acct, plan_id, *, lock=False):
    stmt = select(m.Plan).where(m.Plan.id == plan_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    row = db.scalar(stmt)
    if not row or row.account_id != acct.id:
        fail("NOT_FOUND", "Unknown plan on this account")
    return row


def is_unapproved_draft(db, acct, plan_id, spec=None):
    if plan_id:
        row = plan(db, acct, plan_id)
        if row.state != "draft" or row.approved_version is not None:
            return False
        revision = db.get(m.Revision, (row.id, row.version))
        current_spec = revision.spec if revision else {}
    else:
        current_spec = {}
    proposed_spec = spec.model_dump(mode="python") if hasattr(spec, "model_dump") else (spec or {})
    return not any(
        candidate.get("attached") or candidate.get("external") or candidate.get("positions")
        for candidate in (current_spec, proposed_spec)
    )


def is_database_only_archive(db, acct, plan_id, version):
    row = plan(db, acct, plan_id)
    return (row.approved_version is None and row.version == version
            and row.state in {"draft", "archived"})


def _original_fill_guards(db, plan, approved, conditions):
    """Read only. Never add a second rule, or attach an entry guard to a scale-in."""
    frames = {}
    guards = {}
    for condition in conditions:
        evidence = condition.evidence
        position = evidence.get("position_id")
        if not position or evidence.get("transferred_to"):
            continue
        inherited = evidence.get("fill_guard")
        version = inherited["version"] if inherited else plan.approved_version
        if version not in frames:
            revision = approved if version == plan.approved_version else db.get(m.Revision, (plan.id, version))
            steps = revision.spec["steps"] if revision else []
            frames[version] = {
                step["id"]: capture["timeframe"] for step in steps
                if (capture := (step.get("condition") or {}).get("capture")) and capture.get("protect_fill")
            }
        step_id = inherited["step_id"] if inherited else condition.step_id
        if frame := frames[version].get(step_id):
            state = inherited["state"] if inherited else evidence
            status = state.get("protection_status") or "waiting"
            if state.get("status") == "needs_review" or evidence.get("guard_waiting") not in (None, "DEPENDENCY_PENDING"):
                status = "needs_review"
            guards[position] = dict(timeframe=frame, version=version, status=status)
    return guards


def pending_risk(acct, order, at):
    from .group_risk import exposure
    from .money import reserved_fee
    from .reconciliation import matches

    snap = acct.snapshot
    if (not acct.sequence or not snap.get("complete") or snap.get("errors")
            or snap.get("reconcile_next_snapshot") or not 0 <= at-snap["captured_at"] <= FRESH_MS):
        return None
    tickets = [o for o in snap["orders"] if o["ticket"] == order["ticket"]]
    if len(tickets) != 1 or tickets[0]["status"] != "pending" or not matches(order,tickets[0]):
        return None
    live = tickets[0]
    try:
        _, risk = exposure(acct,{order["ticket"]},at)
        fee = reserved_fee(acct,live,at)
    except CapabilityError:
        return None
    return dict(price=live["open_price"], sl=live["sl"], lots=live["lots"],
                risk=format(risk,"f"),fee=format(fee,"f"),at=snap["captured_at"])


def plan_view(db, row, *, with_broker_review=True):
    from .entry_signal import summary
    from .reconciliation import broker_review

    revision = db.get(m.Revision, (row.id, row.version))
    approved = db.get(m.Revision, (row.id, row.approved_version)) if row.approved_version else None
    commands = list(db.scalars(select(m.Command).where(m.Command.plan_id == row.id)))
    account_row = db.get(m.Account, row.account_id) if with_broker_review else None
    conditions = list(db.scalars(select(m.ConditionState).where(m.ConditionState.plan_id == row.id,
                                  m.ConditionState.version == row.approved_version)))
    review = {"broker_review": broker_review(account_row, commands)} if with_broker_review else {}
    if with_broker_review:
        review["timeline"] = [{"id": e.id, "kind": e.kind, "observed_at": e.observed_at,
                               "command_id": e.command_id, "payload": {
                               **({k: v for k, v in (e.payload.get("evidence") or {}).items()
                                   if k in {"threshold","close","previous","prior_level","observed_minutes","code","reason"}}
                                  if e.kind == "market_close_checked" else {}),
                               **({k: e.payload[k] for k in ("code","message","deadline","existing_positions_unchanged")
                                   if k in e.payload} if e.kind in {"management_blocked","plan_expired","workflow_issue","workflow_recovered"} else {}),
                               **({"entry_buffer": e.payload["evidence"]["entry_buffer"]}
                                  if e.kind == "market_close_checked" and
                                  (e.payload.get("evidence") or {}).get("entry_buffer") else {}),
                               **{k: e.payload[k] for k in
                               (("branch","first","last","quote","peak","order_type","price","limit","boundary","checks","start","window","until","lots","worst_risk","spread","ambiguous")
                                if e.kind.startswith("opening_") else ()) +
                               (("price","limit") if e.kind in {"rolling_reprice","trend_chase_dispatch"} else ()) +
                               (("outcome", "close_at", "deadline", "checked_at") if e.kind == "market_close_checked" else ()) +
                               (("lots", "previous") if e.kind.startswith("initial_stop_") else ()) +
                               (("status", "used_lots", "scale_order", "scale_target") if e.kind == "scale_updated" else ()) +
                               (("side",) if e.kind in {"capture_protected", "capture_protection_noop"} else ()) +
                               (("bar_start", "bar_end", "high", "low", "side", "timeframe", "once_at",
                                 "offset", "atr", "atr_period", "atr_multiplier", "previous_sl",
                                 "stop", "parent_step", "observed_at", "execution_deadline")
                                if e.kind in {"trail_triggered", "trail_preserved", "protection_missed", "protection_frozen"} else ()) +
                               ("entry_buffer", "stop_calculation", "step_id", "ticket", "control", "reason", "handoff_id", "from_plan", "to_plan", "position_id",
                                "current_sl", "target_sl", "sl", "version", "protection_evidence") if k in e.payload}}}
                              for e in db.scalars(select(m.Event).where(m.Event.plan_id == row.id,
                                  m.Event.account_id == row.account_id, m.Event.kind != "protection_notified").order_by(m.Event.observed_at.desc(),
                                  m.Event.id.desc()))]
        steps = approved.spec["steps"] if approved else []
        expanded = None
        if approved and approved.spec.get("entry_policy"):
            from .watch_scope import current
            if current(db, row):
                from .touch import expand
                expanded = expand(db, row, PlanSpec.model_validate(approved.spec))
                steps = expanded.model_dump(mode="json", exclude_none=True)["steps"]
        submitted = {c.step_id for c in commands if c.version == row.approved_version}
        submitted.update(c.step_id for c in conditions if c.evidence.get("entry_skipped") or c.evidence.get("consumed"))
        filled = {c.step_id for c in commands if c.version == row.approved_version and c.state == "succeeded"
                  and (c.payload["action"] != "open"
                       or ((c.result or {}).get("order") or {}).get("status") == "position")}
        filled.update(c.step_id for c in conditions if c.evidence.get("confirmed"))
        moved = {c.step_id for c in conditions if c.evidence.get("transferred_to")}
        owned = []
        if approved and approved.spec.get("schema_version")==2:
            from .positions import current_openings, describe, identity_index, same_order
            owned = db.scalars(select(m.Position).join(m.Assignment, m.Assignment.position_id == m.Position.id)
                .where(m.Assignment.plan_id == row.id, m.Assignment.version == row.approved_version,
                       m.Assignment.account_id == row.account_id, m.Assignment.ended_at.is_(None),
                       m.Position.account_id == row.account_id)).all()
            index = identity_index(db, account_row) if owned else None
            review["managed_positions"] = []
            guards = _original_fill_guards(db, row, approved, conditions)
            for p in owned:
                info = describe(index, p)
                active = next((g for g in info["assignments"] if g["ended_at"] is None), None)
                review["managed_positions"].append(dict(
                    position_id=p.id, ticket=p.ticket, source_plan_id=p.source_plan_id,
                    **({"original_fill_guard": guards[p.id]} if p.id in guards else {}),
                    original_lots=p.anchor["lots"],
                    initial_sl=p.anchor.get("risk_sl", p.anchor["sl"]),
                    risk_basis=p.anchor.get("risk_basis", "entry" if p.source_plan_id else "adoption"),
                    tickets=info["tickets"], assignments=info["assignments"],
                    manager_plan_id=active["plan_id"] if active else None,
                    manager_version=active["version"] if active else None,
                    manager_generation=active["generation"] if active else None,
                    manager_started_at=active["started_at"] if active else None))
            openings = current_openings(db, account_row, owned)
            by_ticket = {o["ticket"]:o for o in account_row.snapshot.get("orders", [])}
            if owned or approved.spec.get("external") or approved.spec.get("positions"):
                pending = [o for o in review["broker_review"]["orders"]
                           if (approved.spec.get("entry_policy") or approved.spec.get("split_entry") or any((s.get("condition") or {}).get("scale") for s in steps)) and o["status"] == "pending"]
                review["broker_review"]["orders"] = pending + [by_ticket[p.ticket] for p in owned
                    if p.ticket in by_ticket and same_order(p, by_ticket[p.ticket], openings)]
        if approved and any(s.get("portions") for s in steps):
            from .portions import summary as portion_summary
            if allocation := portion_summary(db,account_row,row,steps,conditions,owned,review["broker_review"]):
                review["allocation"] = allocation
        if approved and approved.spec.get("split_entry"):
            from .pending_entry import split_status

            review["split_entries"] = split_status(db, row, steps, commands, conditions)
        live = bool(review["broker_review"]["orders"])
        def deadline(step):
            key="add_deadline" if step.get("module")=="add" else "entry_deadline"
            return approved.spec.get(key) or approved.spec["expires_at"]

        review["broker_review"]["next_steps"] = [
            s["id"] for s in steps if row.state in {"active", "approved", "paused_entries", "expiring"}
            and (s.get("trigger") or s["intent"].get("position_step")) not in moved and s["id"] not in submitted and (not s.get("after") or s["after"] in filled)
            and (s["intent"]["action"] != "open" or (row.state != "paused_entries" and (deadline(s) is None or now_ms() < deadline(s))
                and not account_row.snapshot.get("protection_conflicts")))
            and (not s["intent"].get("position_step") or live)]
    capture_step = next((s for s in (approved or revision).spec["steps"]
                         if (s.get("condition") or {}).get("capture") or (s.get("condition") or {}).get("signal")), None)
    managed = next((c for c in conditions if c.evidence.get("position_id") and c.evidence.get("anchor")
                    and not c.evidence.get("transferred_to")), None)
    pending_entry = None
    if approved and approved.spec.get("schema_version") == 2:
        first = approved.spec["steps"][0]
        if (first.get("module") == "entry" and first["intent"].get("action") == "open"
                and first["intent"].get("order_type") not in {"buy", "sell"}
                and not (first.get("condition") or {}).get("capture")):
            entry_cmd = next((c for c in commands if c.version == row.approved_version
                and c.step_id == first["id"] and c.state == "succeeded"
                and ((c.result or {}).get("order") or {}).get("status") == "pending"), None)
            entry_state = next((c for c in conditions if c.step_id == first["id"]), None)
            from .order_target import tracked_entry
            if tracked_entry(first) and entry_state:
                latest=entry_state.evidence.get("entry_command_id")
                if latest:
                    entry_cmd=next((c for c in commands if c.id==latest and c.state=="succeeded"
                        and ((c.result or {}).get("order") or {}).get("status")=="pending"),None)
            if entry_cmd and not (entry_state and entry_state.evidence.get("anchor")):
                pending_entry = (first, entry_cmd, entry_state.evidence if entry_state else {})
    if capture_step or (approved or revision).spec.get("attached") or managed or pending_entry:
        step_id = (managed.step_id if managed else pending_entry[0]["id"] if pending_entry
                   else capture_step["id"] if capture_step else "holding")
        evidence = next((c.evidence for c in conditions if c.step_id == step_id), {})
        if managed:
            anchor = evidence["anchor"]
            evidence = {**evidence, "status": "managing", "entry": anchor["open_price"],
                        "initial_sl": anchor.get("risk_sl", anchor["sl"]), "lots": anchor["lots"]}
            if with_broker_review:
                from .revisions import rule_details
                ids = {c.evidence["position_id"] for c in conditions if c.evidence.get("position_id")}
                closed = set(db.scalars(select(m.Position.id).where(
                    m.Position.account_id == row.account_id, m.Position.id.in_(ids),
                    m.Position.status == "closed"))) if ids - {p.id for p in owned} else set()
                review["rules"] = rule_details(row, approved.spec, commands, conditions, owned,
                    account_row.snapshot or {}, review["broker_review"], closed, expanded=expanded)
        elif pending_entry:
            first, entry_cmd, evidence = pending_entry
            order = entry_cmd.result["order"]
            prior_status = evidence.get("status")
            cancel = next((c for c in commands if c.version == row.approved_version
                           and c.step_id == "entry-cancel"), None)
            evidence = {**evidence, "status": "pending_entry", "entry": evidence.get("verified_price") or order["open_price"],
                        "initial_sl": order.get("sl"), "lots": order["lots"],
                        "ticket": order["ticket"], "filled": False,
                        "order_type": order["order_type"],
                        "expires_at": entry_cmd.payload.get("pending_until") or approved.spec.get("entry_deadline") or approved.spec["expires_at"]}
            if evidence.get("stop_cancel"):
                cancel = next((c for c in commands if c.id == evidence["stop_cancel"]), None)
                if prior_status == "needs_review":
                    evidence.update(status=prior_status, initial_sl=None, lots=None, entry=None)
                elif not evidence.get("cancelling"):
                    evidence.update(status=prior_status or "waiting", ticket=None, initial_sl=None,
                                    lots=None, entry=None, order_type=None)
            if cancel:
                evidence["cancel_command_id"] = cancel.id
                evidence["cancelling"] = bool(evidence.get("cancelling")) or cancel.state in ACTIVE
            if with_broker_review:
                review["broker_review"]["next_steps"] = []
        review["watch"] = {k: evidence[k] for k in ("status", "entry", "initial_sl", "lots", "reference_start",
                           "trigger_bar_start", "filled", "ticket", "protection_sl", "protection_status", "native_deadline", "current_sl",
                           "reason", "waiting_for", "order_type", "expires_at", "reprice_id", "cancelling", "cancel_command_id") if k in evidence}
        if pending_entry and not managed:
            if with_broker_review and evidence.get("ticket") and (
                    (first.get("condition") or {}).get("signal") or {}).get("trend_pending_v1"):
                stamp = now_ms()
                watch = review["watch"]
                watch["broker"] = pending_risk(account_row,order,stamp)
                estimate = evidence.get("rolling_estimate") or {}
                if (watch["broker"] and estimate.get("ticket") == order["ticket"]
                        and 0 <= stamp - estimate["at"] < FRESH_MS
                        and stamp < estimate["period_end"]):
                    watch["target"] = estimate
            root = evidence.get("stop_evidence") or {}
            if root.get("sl") and root.get("observed_at"):
                review["watch"].update(candidate_sl=root["sl"], candidate_at=root["observed_at"])
        if any(c.state == "unknown" for c in commands):
            review["watch"]["waiting_for"] = "RESULT_UNKNOWN"
        from .position_watch import next_action
        review["watch"].update(next_action(row, (approved or revision).spec, evidence, commands, conditions))
        if managed and row.state in {"active","paused_entries"} and not any(c.state in ACTIVE for c in commands):
            from .scale_signals import describe as describe_scale
            for item in approved.spec["steps"]:
                if (item.get("condition") or {}).get("scale"):
                    progress=next((c.evidence for c in conditions if c.step_id==item["id"]),{})
                    if progress.get("group"):
                        review["watch"]["next"]=describe_scale(PlanSpec.model_validate(approved.spec).steps[approved.spec["steps"].index(item)],progress)
                        break
        if managed and review.get("rules"):
            waiting = next((rule for rule in review["rules"] if rule["state"] == "waiting"), None)
            if waiting and row.state in {"active", "paused_entries"} and not any(c.state in ACTIVE for c in commands):
                review["watch"]["next"] = (waiting["label"] if waiting.get("trigger_kind") else
                    f"{waiting['side']} {waiting['comparison']} {waiting['level']} · {waiting['label']}")
        if managed and row.state in {"active","paused_entries"} and not any(c.state in ACTIVE for c in commands):
            from .group_exit import next_exit
            if summary_text := next_exit(db, row, approved.spec, conditions):
                review["watch"]["next"] = summary_text
        if row.state in {"active", "paused_entries"} and any(
                c.state in {"rejected", "expired"} and c.step_id in {
                    s["id"] for s in approved.spec["steps"] if s["intent"].get("position_step")}
                for c in commands if c.version == row.approved_version):
            review["watch"].update(status="needs_review", reason="management_failed", next="核对未完成的管理指令")
        if row.state in {"active","paused_entries"}:
            for condition in conditions:
                fact = condition.evidence
                if fact.get("exit_interrupted") or fact.get("portion_blocked"):
                    review["watch"].update(status="needs_review",reason=fact.get("reason"),next="核对未完成平仓与实际余量")
                    break
                if fact.get("window_missed") or fact.get("reason") == "REFERENCE_CLOSED":
                    review["watch"].update(status="needs_review", reason=fact.get("reason"),
                        next="重新选择参考仓" if fact.get("reason") == "REFERENCE_CLOSED" else "核对超窗未平持仓")
                    break
                if fact.get("drawdown", {}).get("peak_r") and not fact.get("consumed"):
                    state = fact["drawdown"]
                    if not fact.get("exit_signal") and not fact.get("portion"):
                        review["watch"]["next"] = (f"最高 {Decimal(state['peak_r']):.2f}R · "
                                                  f"回落至 {Decimal(state['exit_r']):.2f}R 触发平仓")
    if row.state == "released":
        review["watch"] = {"status": "released", "next": "已解除托管"}
        review["rules"] = []
    if row.state == "transferred":
        review["watch"] = {"status": "transferred", "next": "已转交"}
        review["rules"] = []
    if approved:
        from .entry_preparation import prepared
        preparation = prepared(db, row)
        from .watch_policy import is_protection_version
        if is_protection_version(db, row) or (preparation and preparation.value.get("watch_v1")):
            review["watch_protection"] = True
            from .watch_scope import current
            scope = current(db, row)
            if scope:
                review["watch_scope"] = {"version": scope.version, "spec": scope.spec}
        if preparation:
            review["entry_preparation"] = preparation.value
        from .supervision import view
        review["supervision"] = view(db, row, approved.spec, review.get("watch", {}), commands)
        first = next(iter(approved.spec.get("steps", [])), None)
        if (first and (first.get("condition") or {}).get("signal")
                and first["intent"].get("order_type") in {"buy", "sell"}
                and not any(c.version == row.approved_version and c.step_id == first["id"] for c in commands)):
            evidence = next((c.evidence for c in conditions if c.step_id == first["id"]), {})
            supervision = review["supervision"]
            supervision["last_evaluated_at"] = evidence.get("evaluated_at") or (
                evidence.get("frozen_trigger") or {}).get("observed_at")
            if evidence.get("input_waiting") and supervision["status"] == "watching":
                supervision.update(status="waiting", reason=evidence["input_waiting"],
                                   next_action=evidence.get("input_reason") or "等待行情核验")
    if with_broker_review:
        from .watch_policy import enabled as watch_enabled
        if watch_enabled(account_row) and row.version > 1:
            review["past_approvals"] = [
                dict(version=r.version, spec=r.spec, approved_at=r.approved_at)
                for r in db.scalars(select(m.Revision).where(
                    m.Revision.account_id == row.account_id, m.Revision.plan_id == row.id,
                    m.Revision.version < (row.approved_version or 0),
                    m.Revision.approved_at.is_not(None)).order_by(m.Revision.version.desc()))
            ]
        from .workflow import read
        if projected := read(db, account_row, row.id):
            review["workflow"] = projected[0]["workflow"]
            if approved and row.version != row.approved_version and not review["workflow"]["candidate_version"]:
                revision = approved
    if approved and approved.spec.get("entry_policy"):
        from .touch import progress
        review["entry_progress"] = progress(db, db.get(m.Account, row.account_id), row)
    return {**review, "id": row.id, "account_id": row.account_id, "version": row.version,
            "approved_version": row.approved_version, "state": row.state,
            "spec": revision.spec, "digest": revision.digest,
            "entry_summary": summary(revision.spec),
            "approved_entry_summary": summary(approved.spec) if approved else None,
            "approved_spec": approved.spec if approved else None,
            "conditions": [{"step_id": c.step_id, "version": c.version, "evidence": c.evidence}
                           for c in conditions],
            "commands": [command_view(c) for c in commands]}


def idempotent(db, acct, query, operation, *, operation_name=None):
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy import text

        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                   {"key": f"trading:{acct.id}:{query.idempotency_key}"})
    body = query.model_dump(mode="json", exclude={"idempotency_key"}, exclude_unset=True)
    intent = digest({"operation": operation_name or operation.__name__, "body": body})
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
    from .entry_preparation import mode, require_single_entry

    require_single_entry(q.spec)
    from .watch_policy import admit_revision, workflow_allowed
    if q.spec.touch and q.opening_choice:
        fail("TOUCH_ONLY", "触价挂单不支持开市补入")
    if q.spec.management_end=="until_flat":
        from .workflow_actions import require_capability
        require_capability(db)

    existing = plan(db, acct, q.plan_id, lock=True) if q.plan_id else None
    previous = (PlanSpec.model_validate(db.get(m.Revision, (existing.id, existing.approved_version)).spec)
                if existing and existing.approved_version else None)
    if q.spec.management_end == "until_flat" and not workflow_allowed(acct, q.spec.touch):
        from .watch_policy import is_protection_version, live_watch
        if not (live_watch(acct) and previous and q.spec.positions
                and (previous.touch or is_protection_version(db, existing))
                and all(s.module == "protection" and s.intent.action == "modify" for s in q.spec.steps)):
            fail("DEMO_POLICY", "当前账户未开放此类持续管理计划")
    admit_revision(db, acct, existing, q.spec, previous, draft=True)
    if q.entry_terms:
        terms = q.entry_terms
        if not mode(q.spec) or not q.spec.entry_deadline or (existing and existing.approved_version):
            fail("INVALID_ENTRY", "相对期限只适用于未批准的条件入场")
        body = q.spec.model_dump(exclude_unset=True)
        if terms.hours:
            body["entry_deadline"] = now_ms() + terms.hours * 3600000
        if terms.days and q.spec.management_end == "fixed":
            body["expires_at"] = body["entry_deadline"] + terms.days * 86400000
        try:
            q = q.model_copy(update={"spec": PlanSpec.model_validate(body)})
        except ValueError:
            fail("ENTRY_DEADLINE", "请核对入场、加仓与管理期限")
    isolated_draft = (mode(q.spec) or q.spec.entry_draft_v1) and (existing is None or (
        existing.state == "draft" and existing.approved_version is None))
    if not isolated_draft:
        ensure_mutable(db, acct)
    if q.spec.template_source:
        from .templates import verify_source
        verify_source(db,acct,q)
    if demo_only_capture(acct, q.spec):
        fail("DEMO_POLICY", "M1 回撤捕捉目前仅可用于模拟账户")
    if q.spec.steps and q.spec.management_due(now_ms()):
        fail("PLAN_EXPIRED", "Plan expiry must be in the future")
    if existing:
        row = existing
        if row.state == "archived":
            fail("PLAN_STOPPED", "计划已归档")
    else:
        row = m.Plan(id=uid(), account_id=acct.id, version=0, state="draft")
        db.add(row)
    if not q.spec.steps and (row.approved_version is not None or row.state != "draft"):
        fail("PLAN_NOT_AMENDABLE", "只有未批准的草稿可以保存为待加入持仓")
    if row.version != q.expected_version:
        fail("VERSION_CONFLICT", "Reload current plan before editing")
    row.version += 1
    spec = q.spec.model_dump(mode="json", exclude_unset=True)
    if q.spec.touch:
        spec.setdefault("notify_ntfy", True)
        spec["entry_policy"] = q.spec.entry_policy.model_dump()
    if q.spec.schema_version == 2:
        from ..config import settings
        from .market_basis import bind_levels
        bind_levels(db, acct, spec, required=settings.trading_runtime_enabled)
        if any(step.exit_offset for step in q.spec.steps):
            from .managed_exit import bind_offsets
            prior = db.get(m.Revision, (row.id, row.approved_version)) if row.approved_version else None
            bind_offsets(db, acct, spec, prior.spec if prior else {}, now_ms())
    if q.spec.steps and q.spec.steps[0].condition.signal:
        from .entry_quality import bind_draft
        from .entry_signal import bind
        bind_draft(db,acct,row,q.spec.steps[0],spec["steps"][0],now_ms(),bind)
    if q.spec.schema_version == 2:
        from .candle_stop import bind as bind_stops
        from .entry_preparation import check_stop_account
        from .revisions import identify
        check_stop_account(acct,q.spec)
        bind_stops(db,acct,spec)
        identify(db, row, spec)
        if previous and q.spec.positions:
            from .watch_policy import is_protection_version
            if is_protection_version(db, row):
                # A TP is a desired broker value. Returning A → B → A must not
                # reuse a consumed command from the first approval.
                for item in spec["steps"]:
                    if item["intent"].get("tp") is not None and item["intent"]["action"] == "modify":
                        item["rule_id"] = uid()
    if q.spec.opening_policy_v2 is not None or q.spec.opening_policy_v3 is not None:
        fail("OPENING_POLICY", "开市授权必须由服务端生成")
    if q.opening_choice:
        if q.spec.steps and q.spec.steps[0].condition.signal and q.spec.steps[0].condition.signal.trend_pending_v1:
            fail("OPENING_POLICY", "滚动挂单不能使用固定价开市授权")
        from ..history_retention import lock_reference_values
        from .opening_policy import build
        if row.approved_version or row.state != "draft":
            fail("OPENING_POLICY", "开市策略仅适用于首次审批")
        policy = build(db, acct, PlanSpec.model_validate(spec), q.opening_choice, now_ms())
        spec["opening_policy_v3" if q.opening_choice.clock else "opening_policy_v2"] = policy
        lock_reference_values(db, {"composite_revision_id": policy["source"]["revision_id"]})
    # Explicit source references also participate in normal history reclamation fences.
    for index, step in enumerate(q.spec.steps):
        from .boundaries import require
        require(db, acct, step)
        trigger = step.condition.managed_exit
        if trigger and trigger.candle:
            from ..history_retention import lock_reference_values
            from ..storage import CompositeRevision
            from .managed_exit import candles, candles_covering, check_trend_grid, trend_window

            bars = (candles_covering(db, trigger.candle, step.intent.symbol, now_ms(), trigger.points[0].start)
                    if trigger.points else candles(db, trigger.candle, step.intent.symbol, now_ms(), 1))
            if trigger.points:
                from .order_target import contract
                check_trend_grid(trigger.points,Decimal(contract(acct, step.intent)["tick_size"]))
                trend_window(db,trigger.candle,bars,trigger.points,now_ms())
            check_terminal(db, acct, db.get(CompositeRevision, trigger.candle.revision_id), step.intent.symbol)
            lock_reference_values(db, {"composite_revision_id": trigger.candle.revision_id})
        if step.exit_window_seconds and trigger and trigger.execute_at:
            previous = db.get(m.Revision, (row.id, row.approved_version)) if row.approved_version else None
            retained = previous and any(s.get("rule_id") == spec["steps"][index].get("rule_id")
                and s.get("rule_id") and s["condition"] == spec["steps"][index]["condition"] for s in previous.spec["steps"])
            if not retained and (trigger.execute_at <= now_ms() or q.spec.management_due(trigger.execute_at)):
                fail("EXIT_WINDOW_MISSED", "请设置管理截止前的未来平仓时刻")
        if step.condition.drawing:
            from .drawing_exit import check_binding

            check_binding(db, step)
        if step.condition.dynamic:
            from ..history_retention import lock_reference_values
            from ..storage import CompositeRevision, Instrument, MarketComposite
            binding = step.condition.dynamic
            revision = db.get(CompositeRevision, binding.revision_id)
            if not revision or revision.composite_id != binding.composite_id:
                fail("SOURCE_BINDING_CHANGED", "Self-built source revision unavailable")
            composite = db.get(MarketComposite, revision.composite_id)
            check_terminal(db, acct, revision, step.intent.symbol)
            symbol = db.get(Instrument, composite.instrument_id).symbol
            if symbol.replace("_", "").replace("/", "") != step.intent.symbol:
                fail("SOURCE_BINDING_CHANGED", "Self-built series must match the traded symbol")
            if (binding.history_version_id and binding.history_version_id != revision.history_version_id) or (
                    binding.mapping_id and binding.mapping_id != revision.mapping_id):
                fail("SOURCE_BINDING_CHANGED", "History version or mapping differs from the approved revision")
            spec["steps"][index]["condition"]["dynamic"].update(
                history_version_id=revision.history_version_id, mapping_id=revision.mapping_id)
            lock_reference_values(db, {"composite_revision_id": revision.id})
        if step.condition.capture:
            from ..history_retention import lock_reference_values
            from ..storage import CompositeRevision, Instrument, MarketComposite
            binding = step.condition.capture
            from . import btc_feed

            if binding.composite_id.startswith(btc_feed.PREFIX):
                selected = btc_feed.source(db, acct)
                if (not selected or step.intent.symbol != "BTCUSD" or binding.composite_id != selected["composite_id"]
                        or binding.calendar != "utc" or binding.revision_id != selected["revision_id"]
                        or binding.mapping_id or binding.history_version_id not in {None, binding.revision_id}):
                    fail("SOURCE_BINDING_CHANGED", "请刷新 Dukascopy BTCUSD 行情绑定")
                spec["steps"][index]["condition"]["capture"]["history_version_id"] = binding.revision_id
                lock_reference_values(db, {"history_version_id": binding.revision_id})
                continue
            revision = db.get(CompositeRevision, binding.revision_id)
            if not revision or revision.composite_id != binding.composite_id:
                fail("SOURCE_BINDING_CHANGED", "Capture source revision unavailable")
            composite = db.get(MarketComposite, binding.composite_id)
            check_terminal(db, acct, revision, step.intent.symbol)
            instrument = db.get(Instrument, composite.instrument_id) if composite else None
            if not instrument or instrument.symbol.replace("_", "").replace("/", "") != step.intent.symbol:
                fail("SOURCE_BINDING_CHANGED", "Capture source must match the traded symbol")
            if revision.rules.get("aggregation_calendar") != binding.calendar:
                fail("SOURCE_BINDING_CHANGED", "Capture source calendar differs from the approved plan")
            if (binding.history_version_id and binding.history_version_id != revision.history_version_id) or (
                    binding.mapping_id and binding.mapping_id != revision.mapping_id):
                fail("SOURCE_BINDING_CHANGED", "Capture history or live mapping differs from the approved revision")
            spec["steps"][index]["condition"]["capture"].update(
                history_version_id=revision.history_version_id, mapping_id=revision.mapping_id)
            lock_reference_values(db, {"composite_revision_id": revision.id})
    db.flush()
    db.add(m.Revision(plan_id=row.id, version=row.version, account_id=acct.id, spec=spec, digest=digest(spec)))
    # Existing positions stay with their immutable approved revision.
    db.flush()
    event(db, acct, "plan_saved", {"version": row.version}, plan_id=row.id)
    return plan_view(db, row)


def save_draft_plan(db, acct, q):
    """Keep ordinary draft edits independent of bridge snapshots, with a state fence."""
    if q.plan_id:
        row = plan(db, acct, q.plan_id, lock=True)
        if row.state != "draft" or row.approved_version is not None:
            fail("VERSION_CONFLICT", "计划状态已变化，请重新打开后再保存")
    return save_plan(db, acct, q)


def apply_plan(db, acct, q):
    from .revisions import apply
    ensure_mutable(db, acct)
    row = plan(db, acct, q.plan_id, lock=True)
    if row.state == "archived":
        fail("PLAN_STOPPED", "计划已归档")
    from .workflow_actions import withdrawn
    if withdrawn(db,row):
        fail("VERSION_CONFLICT","此修改已撤回")
    if not row.approved_version and db.get(m.Revision,(row.id,row.version)).spec.get("entry_policy"):
        fail("REVIEW_REQUIRED","触价计划须审阅后启动值守")
    return apply(db, acct, row, q)


def preview(db, acct, row):
    from .workflow_actions import withdrawn
    if withdrawn(db,row):
        fail("VERSION_CONFLICT","此修改已撤回")
    spec = db.get(m.Revision, (row.id, row.version)).spec
    first = (spec.get("steps") or [{}])[0]
    if row.state == "draft" and (spec.get("entry_policy") or spec.get("split_entry") or (first.get("condition") or {}).get("signal")
            or first.get("intent", {}).get("entry_policy") == "candle_capture_v2"
            or (first.get("module") == "entry" and first["intent"].get("sizing") == "risk_budget_usd_v1")):
        from .entry_preparation import review
        return review(db, acct, row)
    if spec.get("schema_version") == 2:
        from .revisions import review
        return review(db, acct, row)
    spec = PlanSpec.model_validate(db.get(m.Revision, (row.id, row.version)).spec)
    issues = [b for b in blockers(acct, now_ms()) if b not in {"ACCOUNT_DISABLED", "TRADING_ALLOWED"}]
    if demo_only_capture(acct, spec):
        issues.append("DEMO_POLICY")
    if acct.snapshot.get("protection_conflicts") and any(s.intent.action == "open" for s in spec.steps):
        issues.append("PROTECTION_CHANGED")
    if spec.management_due(now_ms()):
        issues.append("PLAN_EXPIRED")
    checks = []
    impacts = []
    from ..capabilities.context import CapabilityError
    from .manual import impact

    if spec.attached:
        from .position_watch import attachment

        try:
            attachment(db, acct, row, spec)
        except CapabilityError as error:
            issues.append(error.code)
            checks.append({"step_id": "holding", "error": error.result()})
    from .exits import check_exit_sizes
    for step in spec.steps:
        if step.intent.protection_policy == "explicit_clear_sl_demo_v1" or (step.intent.action == "modify" and
                step.intent.sl is not None and Decimal(step.intent.sl) <= 0):
            issues.append("STOP_REQUIRED")
            continue
        if acct.identity["environment"] == "live" and step.condition.dynamic and step.condition.dynamic.root_policy == "submit_observed_h4_demo_v1":
            issues.append("DEMO_POLICY")
            continue
        if step.condition.capture:
            from .inputs import candle_capture_sample

            try:
                from .order_target import short_target

                sample = candle_capture_sample(db, step.condition.capture, at=now_ms())
                target = short_target(acct, step.intent, sample, now_ms())
                from .order_target import contract
                check_exit_sizes(spec, step.id, Decimal(target["lots"]), contract(acct, step.intent))
            except CapabilityError as error:
                issues.append(error.code)
                checks.append({"step_id": step.id, "error": error.result()})
                continue
            checks.append({"step_id": step.id, "check": {
                "target": {k: target[k] for k in ("entry", "initial_sl", "lots", "reference_start", "atr14")}}})
            continue
        if step.condition.drawing:
            from .drawing_exit import check_binding

            try:
                check_binding(db, step)
            except CapabilityError as error:
                issues.append(error.code)
                checks.append({"step_id": step.id, "error": error.result()})
                continue
        if step.intent.action == "open":
            rule = next((r for r in acct.snapshot.get("instruments", []) if r["symbol"] == step.intent.symbol), None)
            if rule:
                try:
                    check_exit_sizes(spec, step.id, Decimal(step.intent.lots), rule)
                except CapabilityError as error:
                    issues.append(error.code)
                    checks.append({"step_id": step.id, "error": error.result()})
                    continue
        if step.condition.dynamic or step.intent.sizing == "risk_budget_usd_v1":
            checks.append({"step_id": step.id, "check": {"deferred": "fresh source evidence, frozen root and risk-sized quantity required at trigger"}})
            continue
        if step.intent.position_step:
            checks.append({"step_id": step.id, "check": {"deferred": "confirmed original position required"}})
            continue
        try:
            check = check_intent(acct, step.intent.model_dump(exclude_unset=True), now_ms(),
                                 risk_limit=spec.max_account_risk_usd, preview_only=True)
            if manual:=impact(db,acct,step):
                impacts.append(manual)
            checks.append({"step_id": step.id, "check": check})
        except CapabilityError as error:
            checks.append({"step_id": step.id, "error": error.result()})
            issues.append(error.code)
    result={}
    if impacts:
        result=dict(manual_impacts=impacts,impact_digest=digest([row.id,row.version,
            db.get(m.Revision,(row.id,row.version)).digest,impacts]))
    return {**result,"plan_id": row.id, "version": row.version, "issues": sorted(set(issues)), "steps": checks,
            "summary": spec.model_dump(mode="json", exclude_unset=True)}


def demo_only_capture(acct, spec):
    """M1 capture is an accelerated demo acceptance mode, never a live plan."""
    return acct.identity.get("environment") == "live" and any(
        (step.condition.capture and step.condition.capture.timeframe == "M1") or
        (step.condition.scale and (step.condition.scale.repeat == "M1" or
                                   step.condition.scale.once and step.condition.scale.once.timeframe=="M1"))
        for step in spec.steps)


def approve_plan(db, acct, q):
    ensure_mutable(db, acct)
    row = plan(db, acct, q.plan_id, lock=True)
    if row.state == "archived":
        fail("PLAN_STOPPED", "计划已归档")
    rev = db.get(m.Revision, (row.id, row.version))
    if row.version != q.version or rev.digest != q.digest:
        fail("VERSION_CONFLICT", "Confirmation must match the reviewed version and digest")
    if row.approved_version == q.version:
        return plan_view(db, row)
    from .entry_preparation import require_single_entry
    require_single_entry(PlanSpec.model_validate(rev.spec))
    from .touch import admit
    admit(acct, PlanSpec.model_validate(rev.spec))
    if row.approved_version and row.approved_version != q.version:
        fail("APPROVAL_IN_USE", "Create a separate plan while an approved revision has exposure")
    if rev.spec.get("schema_version") == 2:
        fail("REVIEW_REQUIRED", "新版规则需通过差异审阅批准")
    blocked = blockers(acct, now_ms())
    if blocked:
        fail("PREVIEW_BLOCKED", ", ".join(blocked))
    check = preview(db, acct, row)
    if check["issues"]:
        fail("PREVIEW_BLOCKED", ", ".join(check["issues"]))
    from .manual import approve
    approve(db,acct,row,check,q)
    spec = PlanSpec.model_validate(rev.spec)
    if spec.attached:
        from .position_watch import attachment
        from .positions import attach_external

        anchor = attachment(db, acct, row, spec)
        attach_external(db, acct, row, anchor)
        db.add(m.ConditionState(plan_id=row.id, version=row.version, step_id="holding",
               evidence={"status": "managing", "ticket": anchor["ticket"], "filled": True,
                         "anchor": anchor, "lots": anchor["lots"], "entry": anchor["open_price"],
                         "initial_sl": anchor["sl"]}))
    from .references import check_approval
    check_approval(db, rev.spec)
    rev.approved_at = now_ms()
    row.approved_version = row.version
    row.state = "approved"
    from .workflow_actions import advance_if_tracked
    advance_if_tracked(db, row)
    event(db, acct, "plan_approved", {"version": row.version, "digest": rev.digest,
          "approved_by": "mobile-session", "approval_channel": "session_csrf"}, plan_id=row.id)
    if spec.attached:
        from .order_links import record_attachment

        record_attachment(db, acct, row, rev.spec, evidence_id=f"approval:{row.id}:{row.version}")
    return plan_view(db, row)


def approved(db, acct, q, *, allow_expired=False):
    row = plan(db, acct, q.plan_id, lock=True)
    if q.version != row.approved_version:
        fail("NOT_APPROVED", "Only the immutable approved revision can execute")
    rev = db.get(m.Revision, (row.id, q.version))
    if not rev.approved_at:
        fail("NOT_APPROVED", "Mobile user approval required")
    spec = PlanSpec.model_validate(rev.spec)
    if spec.management_due(now_ms()) and not allow_expired:
        fail("PLAN_EXPIRED", "Approved plan expired")
    return row, spec


def submit_command(db, acct, q, *, triggered=False, trigger_evidence=None):
    # Retry returns the existing command even after expiry or a changed snapshot.
    existing = db.scalar(select(m.Command).where(m.Command.account_id == acct.id,
                                                  m.Command.request_id == q.idempotency_key))
    expected = digest({"plan_id": q.plan_id, "version": q.version, "step_id": q.step_id})
    if existing:
        if existing.intent_hash != expected:
            fail("IDEMPOTENCY_CONFLICT", "Request ID already has another intent")
        return command_view(existing)
    if not acct.enabled:
        fail("ACCOUNT_DISABLED", "Trading is disabled on this account")
    row, spec = approved(db, acct, q, allow_expired=triggered)
    if triggered:
        from .scale_engine import expand
        spec=expand(db,acct,row,spec)
    step = next((s for s in spec.steps if s.id == q.step_id), None)
    if step and spec.touch and step.module == "entry":
        fail("CONDITION_REQUIRED", "触价入场由值守统一派发")
    if step and step.condition.scale:
        fail("CONDITION_REQUIRED", "仅可由加仓值守生成具体指令")
    if not step:
        fail("NOT_APPROVED", "Step is outside the approved plan")
    from .entry_preparation import prepared
    preparation = prepared(db, row)
    if preparation and (not triggered or not preparation.value["started_at"]):
        fail("CONDITION_REQUIRED", "该计划只允许值守按已批准的条件提交指令")
    expiry_step = step.condition.kind == "expiry" and step.intent.action == "cancel"
    if spec.management_due(now_ms()) and not expiry_step:
        fail("PLAN_EXPIRED", "Only an approved expiry cancellation may run after expiry")
    cutoff = (spec.add_deadline if step.module == "add" else spec.entry_deadline) or spec.expires_at
    if step.targets:
        fail("CONDITION_REQUIRED", "整组退出由值守按批准目标执行")
    if step.intent.action == "open":
        condition_state = db.get(m.ConditionState, (row.id, q.version, step.id))
        if condition_state and condition_state.evidence.get("consumed"):
            fail("ENTRY_LOCKED", "原始入场已成交")
        if condition_state and condition_state.evidence.get("entry_skipped"):
            fail("ENTRY_SKIPPED", "Approved quantity could not support the planned exits")
    if step.intent.action == "open" and now_ms() >= cutoff:
        fail("ENTRY_DEADLINE", "New entry window has closed")
    if expiry_step and cutoff > now_ms():
        fail("CONDITION_REQUIRED", "The approved cancellation is only available at expiry")
    from .order_target import entry_command
    previous = entry_command(db, row.id, q.version, step.id)
    if previous:
        return command_view(previous)
    if row.state not in {"approved", "active", "paused_entries", "expiring", "direct"}:
        fail("PLAN_STOPPED", "Management is stopped")
    if row.state == "paused_entries" and step.intent.action == "open":
        fail("ENTRIES_PAUSED", "New entries are paused")
    if step.condition.kind != "immediate" and not triggered:
        fail("CONDITION_REQUIRED", "Only the background evaluator may submit a conditional step")
    if step.after:
        dependency = entry_command(db, row.id, q.version, step.after)
        inherited = db.get(m.ConditionState, (row.id, q.version, step.after))
        if not (inherited and inherited.evidence.get("confirmed")) and (not dependency or dependency.state != "succeeded"):
            fail("DEPENDENCY_PENDING", "Previous step has not been confirmed")
    from .commands import blocking, register

    adds_exposure = step.intent.action == "open" or (step.intent.action == "modify" and step.intent.price is not None)
    if blocking(db, acct.id, include_waiting_entries=adds_exposure):
        fail("RECONCILIATION_REQUIRED", "An account command is pending or unknown; do not resubmit")
    from .management import resolve_position
    from .manual import check_approval

    check_approval(db,acct,row,step)
    payload = resolve_position(db, acct, row.id, q.version, step.intent)
    if step.module == "exit":
        from .managed_exit import check_existing_tp
        order = next(o for o in acct.snapshot["orders"] if o["ticket"] == payload["ticket"])
        check_existing_tp(step, order)
    if (step.condition.managed_exit or step.exit_window_seconds) and (not trigger_evidence or not
            trigger_evidence.get("observed_at", 0) <= now_ms() < trigger_evidence.get("execution_deadline", 0)):
        fail("EXIT_WINDOW_MISSED", "等待有效的获批退出触发或重新审阅")
    if step.condition.dynamic:
        if not trigger_evidence or not 0 <= now_ms() - trigger_evidence["observed_at"] <= 15_000:
            fail("ANALYSIS_INPUT_PENDING", "Fresh approved self-built trigger evidence required")
        if step.condition.dynamic.root_policy == "submit_observed_h4_demo_v1":
            from .conditions import freeze_observed_root
            root = freeze_observed_root(trigger_evidence["root"], now_ms())
            buffer = Decimal(step.condition.dynamic.stop_buffer)
            payload["sl"] = format(Decimal(root["low"]) - buffer if payload["order_type"] == "buy"
                                   else Decimal(root["high"]) + buffer, "f")
        if payload["action"] == "open" and payload["order_type"] in {"buy", "sell"}:
            quote = acct.snapshot["quotes"][step.intent.symbol]
            payload["price"] = quote["ask"] if payload["order_type"] == "buy" else quote["bid"]
    if step.condition.capture:
        fail("CONDITION_REQUIRED", "Only the capture controller may submit dynamic entries")
    prepared_entry = bool(preparation and (step.id == spec.steps[0].id or spec.split_entry and step.module == "entry"))
    if step.condition.signal and step.condition.signal.trend_pending_v1:
        from .trend_pending import target
        if not triggered or not prepared_entry:
            fail("CONDITION_REQUIRED", "趋势线挂单须由值守执行")
        payload, evidence = target(db, acct, row, spec, step, now_ms())
        return command_view(register(
            db, acct, row, spec, step, payload, at=now_ms(), request_id=q.idempotency_key,
            command_step=step.id, intent_hash=expected, deadline=evidence["execution_deadline"],
            evidence={"trigger_evidence": evidence},
        ))
    if step.condition.signal:
        from .entry_signal import market_terms, verify_source
        from .order_target import contract
        if not prepared_entry:
            fail("CONDITION_REQUIRED", "请先批准并启动值守")
        from .entry_quality import require_grant
        require_grant(db,acct,step,now_ms(),row.id)
        comparison = verify_source(db, acct, step, now_ms(), trigger_evidence)
        if step.intent.order_type in {"buy", "sell"}:
            frozen = condition_state.evidence.get("frozen_trigger") if condition_state else None
            if not frozen or frozen != trigger_evidence:
                fail("CONDITION_REQUIRED", "等待收盘确认")
            quote = acct.snapshot["quotes"].get(step.intent.symbol)
            if not quote or not 0 <= now_ms() - quote["observed_at"] <= 15000:
                fail("QUOTE_STALE", "等待券商报价")
            payload.update(market_terms(frozen, quote, contract(acct, step.intent), step.intent,
                                        step.condition.signal.max_chase_atr, now_ms()))
            cutoff = min(cutoff, frozen["execution_deadline"])
        trigger_evidence = {**(trigger_evidence or {}), "comparison": comparison}
    if prepared_entry and spec.split_entry:
        from .entry_preparation import check_split_entry
        check_split_entry(db, acct, row, spec, step.id, now_ms())
    if spec.opening_policy and step.module == "entry":
        from .opening_execution import prepare
        terms, observation = prepare(db, acct, row, spec, preparation, now_ms())
        payload.update(terms)
        trigger_evidence = {**(trigger_evidence or {}), "opening":observation}
    if step.initial_stop_v1:
        from .candle_stop import resolve_entry
        if not prepared_entry:
            fail("CONDITION_REQUIRED","动态止损需要批准并启动值守")
        stop = resolve_entry(db,acct,row,step,now_ms(),trigger_evidence)
        payload.update(sl=stop["sl"],entry_policy="fixed_v1")
        trigger_evidence={**(trigger_evidence or {}),"initial_stop":stop}
    pending_order = payload.get("order_type") in {"buy_limit", "sell_limit", "buy_stop", "sell_stop"}
    if spec.schema_version == 2 and pending_order:
        if prepared_entry and not spec.split_entry and preparation.value.get("pending_policy") == "review_on_touch_v1":
            from .entry_session import require_pending
            from .entry_signal import check_pending_side
            require_pending(db, acct, step, now_ms())
            check_pending_side(payload, acct.snapshot["quotes"].get(step.intent.symbol), now_ms())
        payload["pending_until"] = ((observation.get("until") or spec.opening_policy.get("until")) if spec.opening_policy
            and prepared_entry and observation.get("branch") == "retest" else cutoff)
    elif (payload.get("order_type") == "sell_stop" and acct.snapshot.get("pending_expiry_v1")
            and acct.snapshot.get("pending_expiry_receipt_v1")):
        payload["pending_until"] = cutoff
    if step.module == "add":
        from .group_risk import evaluate
        payload, budget = evaluate(db, acct, row, spec, step)
        trigger_evidence = {**(trigger_evidence or {}), "budget":budget}
    elif prepared_entry and spec.schema_version == 2 and (step.initial_stop_v1 or spec.opening_policy or step.intent.sizing == "risk_budget_usd_v1"):
        from .order_target import budget_entry
        budget = budget_entry(acct, spec, step, payload, now_ms())
        payload["lots"] = budget["lots"]
        trigger_evidence = {**(trigger_evidence or {}), "budget": budget}
    elif step.intent.sizing == "risk_budget_usd_v1":
        from .order_target import risk_size

        payload["lots"] = risk_size(acct, step.intent, payload["price"], payload["sl"], now_ms())
    deadline = cutoff if payload["action"] == "open" else spec.expires_at or now_ms()+30_000
    if step.condition.managed_exit or step.exit_window_seconds:
        deadline = min(deadline, trigger_evidence["execution_deadline"])
    cmd = register(db, acct, row, spec, step, payload, at=now_ms(), request_id=q.idempotency_key,
                   command_step=step.id, intent_hash=expected, deadline=now_ms() + 30000 if expiry_step else deadline,
                   evidence={"trigger_evidence": trigger_evidence},
                   wait_before_send=prepared_entry)
    return command_view(cmd)


def archive_plan(db, acct, row, version, reason="reviewed"):
    row.state = "archived"
    from .workflow_actions import advance_if_tracked
    advance_if_tracked(db, row)
    payload = {"version": version}
    if reason == "voided":
        payload["reason"] = reason
    event(db, acct, "plan_archived", payload, plan_id=row.id)
    return plan_view(db, row)


def control_plan(db, acct, q):
    from .entry_preparation import prepared, start

    if q.control == "activate" or q.control_seq is not None:
        marker = db.get(m.PlanControl,q.plan_id)
        if not marker and q.control_seq not in (None, 0):
            fail("VERSION_CONFLICT","值守状态已变化，请重新核对")
        if marker and marker.account_id==acct.id and q.control_seq!=marker.sequence:
            fail("VERSION_CONFLICT","值守状态已变化，请重新核对")
        if q.control == "activate" and marker and marker.account_id == acct.id and marker.facts.get("cancel_entry")==q.version:
            fail("PLAN_STOPPED","本次入场已取消，请先核对结果")
    if q.control in {"activate", "archive"}:
        candidate = plan(db, acct, q.plan_id, lock=True)
        if preparation := prepared(db, candidate):
            row, spec = approved(db, acct, q, allow_expired=q.control == "archive")
            if q.control == "activate" and row.state in {"approved", "paused_entries", "stopped", "active"}:
                if not db.scalar(select(m.Command.id).where(m.Command.plan_id == row.id,
                        m.Command.version==row.approved_version).limit(1)):
                    if not acct.enabled:
                        fail("ACCOUNT_DISABLED","交易已关闭")
                    ensure_mutable(db,acct)
                    from .supervision import require_runtime
                    require_runtime(db,spec.model_dump(),acct.id)
                    from .workflow_actions import record
                    if marker:
                        record(db,row,started_version=row.approved_version)
                    return start(db, acct, row, spec, preparation)
            if q.control == "archive" and not db.scalar(select(m.Command.id).where(
                    m.Command.plan_id == row.id, m.Command.generation.is_not(None)).limit(1)):
                if not db.scalar(select(m.Command.id).where(m.Command.plan_id == row.id, m.Command.state.in_(ACTIVE)).limit(1)):
                    return archive_plan(db, acct, row, q.version, q.archive_reason)
    ensure_mutable(db, acct)
    if not acct.enabled and q.control in {"activate", "pause_entries"}:
        fail("ACCOUNT_DISABLED", "Trading is disabled on this account")
    if q.control == "archive":
        draft = plan(db, acct, q.plan_id, lock=True)
        if draft.state == "draft" and draft.approved_version is None:
            if draft.version != q.version:
                fail("VERSION_CONFLICT", "计划版本已变更，请重新打开详情")
            if (db.scalar(select(m.Revision.version).where(
                    m.Revision.plan_id == draft.id, m.Revision.approved_at.is_not(None)).limit(1))
                or db.scalar(select(m.Command.id).where(m.Command.plan_id == draft.id).limit(1))
                or db.scalar(select(m.Assignment.position_id).where(
                    m.Assignment.plan_id == draft.id, m.Assignment.ended_at.is_(None)).limit(1))):
                fail("RECONCILIATION_REQUIRED", "请先核对计划的批准、指令或持仓记录")
            return archive_plan(db, acct, draft, q.version, q.archive_reason)
    row, spec = approved(db, acct, q, allow_expired=q.control in {"stop_management", "archive"})
    if q.control == "archive":
        if set(blockers(acct, now_ms())) - {"ACCOUNT_DISABLED", "TRADING_ALLOWED"}:
            fail("NOT_READY", "Fresh complete broker snapshot required for archival")
        commands = list(db.scalars(select(m.Command).where(m.Command.plan_id == row.id)))
        from .reconciliation import broker_review

        facts = broker_review(acct, commands)
        if facts["unresolved_commands"]:
            fail("RECONCILIATION_REQUIRED", "Pending or unknown commands prevent archival")
        managed = db.scalar(select(m.Assignment.position_id).where(m.Assignment.account_id == acct.id,
            m.Assignment.plan_id == row.id, m.Assignment.ended_at.is_(None)))
        if managed and (spec.attached or spec.positions or spec.external):
            fail("PLAN_HAS_EXPOSURE", "先转交或结束仍在管理的持仓")
        transferred = set()
        if not managed and row.state in {"transferred", "released"}:
            for evt in db.scalars(select(m.Event).where(m.Event.account_id == acct.id, m.Event.plan_id == row.id,
                    m.Event.kind.in_({"position_transferred", "management_released"}))):
                facts_list = evt.payload.get("items", [evt.payload])
                for item in facts_list:
                    if item.get("ticket") and item.get("position_id"):
                        transferred.add(item["ticket"])
        if any(o["ticket"] not in transferred or o["status"] != "position" for o in facts["orders"]):
            fail("PLAN_HAS_EXPOSURE", "Close/cancel approved exposure before archival")
        if set(facts["unmatched_tickets"]) - transferred:
            fail("RECONCILIATION_REQUIRED", "Verified close/cancel chain required; missing ticket is insufficient")
        return archive_plan(db, acct, row, q.version, q.archive_reason)
    if row.state in {"archived", "completed", "expired", "expiring", "transferred", "released"}:
        fail("PLAN_STOPPED", "Terminal plans cannot resume")
    if q.control == "pause_entries" and row.state == "stopped":
        fail("PLAN_STOPPED", "Reactivate the stopped plan first")
    if q.control == "activate" and spec.schema_version == 1:
        from .positions import legacy_tickets, require_unclaimed
        for ticket in legacy_tickets(db,row,spec.model_dump()):
            require_unclaimed(db,acct,ticket,row.id)
    if q.control == "activate" and spec.schema_version == 2:
        from .handoff import verified_order
        from .revisions import owner
        if blockers(acct, now_ms()) or acct.snapshot.get("reconcile_next_snapshot"):
            fail("NOT_READY", "等待完整持仓快照")
        current = False
        for obs in db.scalars(select(m.ConditionState).where(m.ConditionState.plan_id == row.id,
                m.ConditionState.version == q.version)):
            if obs.evidence.get("exit_triggered") and obs.evidence.get("targets"):
                fail("GROUP_EXIT_INCOMPLETE","分笔退出未完成，请审阅剩余持仓并重新交接")
            pid = obs.evidence.get("position_id")
            if not pid or obs.evidence.get("transferred_to"):
                continue
            pos = db.get(m.Position, pid)
            if pos and pos.status == "closed":
                continue
            grant = owner(db, acct, pid)
            if not grant or grant.plan_id != row.id or grant.version != q.version:
                fail("MANAGEMENT_CONFLICT", "管理权已变更")
            verified_order(db, acct, pos)
            current = True
        if not current:
            fail("MANAGEMENT_CONFLICT", "没有仍在管理的持仓")
    if q.control == "activate":
        from .supervision import require_runtime
        require_runtime(db, spec.model_dump(), acct.id)
    if q.control == "activate" and spec.attached and row.state != "active":
        from .position_watch import attachment

        if row.state == "approved":
            attachment(db, acct, row, spec)
    if q.control == "activate" and row.state == "stopped":
        for obs in db.scalars(select(m.ConditionState).where(m.ConditionState.plan_id == row.id,
                                                              m.ConditionState.version == q.version)):
            if not (obs.evidence.get("exit_triggered") or obs.evidence.get("status") or obs.evidence.get("consumed") or obs.evidence.get("entry_skipped")):
                db.delete(obs)
        event(db, acct, "plan_reactivated", {"version": q.version}, plan_id=row.id)
    from .scale_engine import control as scale_control
    if db.get(m.PlanControl,row.id):
        from .workflow_actions import record
        record(db,row)
        if (q.control == "stop_management" and prepared(db, row) and row.version == row.approved_version
                and not db.scalar(select(m.Command.id).where(m.Command.plan_id == row.id).limit(1))
                and not db.scalar(select(m.Assignment.position_id).where(m.Assignment.plan_id == row.id).limit(1))):
            row.state = "expired"
            event(db, acct, "plan_expired", {"reason": "user_stopped", "version": q.version}, plan_id=row.id)
            return plan_view(db, row)
    scale_control(db,acct,row,spec,q.control,now_ms())
    row.state = {"activate": "active", "pause_entries": "paused_entries", "stop_management": "stopped"}[q.control]
    event(db, acct, "plan_control", {"control": q.control, "version": q.version}, plan_id=row.id)
    return plan_view(db, row)


def control_plan_archive(db, acct, q):
    """Archive an unapproved draft under its plan lock without snapshot serialization."""
    candidate = plan(db, acct, q.plan_id, lock=True)
    if candidate.state == "archived" and candidate.approved_version is None:
        if candidate.version != q.version:
            fail("VERSION_CONFLICT", "计划版本已变更，请重新打开详情")
        return plan_view(db, candidate, with_broker_review=False)
    if candidate.state != "draft" or candidate.approved_version is not None:
        fail("VERSION_CONFLICT", "计划状态已变化，请重新打开详情")
    if candidate.version != q.version:
        fail("VERSION_CONFLICT", "计划版本已变更，请重新打开详情")
    return control_plan(db, acct, q)


def get_command(db, acct, command_id):
    row = db.get(m.Command, command_id)
    if not row or row.account_id != acct.id:
        fail("NOT_FOUND", "Unknown command on this account")
    from .direct_parts import view as direct_view
    return direct_view(db,acct,row)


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
