"""Approval and explicit supervision for standalone deferred entries."""

from decimal import Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import Preference, now_ms
from . import models as m
from .domain import blockers, check_intent, fail
from .schemas import PlanSpec

WAITABLE = {
    "OPENING_WAIT", "PENDING_EXPIRY_UNVERIFIED", "MARKET_CLOSED",
    "NOT_READY", "QUOTE_STALE", "SPREAD_LIMIT", "PENDING_DISTANCE", "DEPENDENCY_PENDING",
    "EQUITY_PAUSED", "EQUITY_LIMIT", "EQUITY_BASIS_PENDING", "ACCOUNT_RISK_UNKNOWN",
    "ACCOUNT_RISK_LIMIT", "RISK_LIMIT", "MARGIN_LIMIT", "FX_QUOTE_STALE", "PROTECTION_CHANGED",
}


def require_single_entry(spec: PlanSpec):
    """Admission only. Previously approved revisions keep their execution contract."""
    if spec.split_entry or sum(
        step.intent.action == "open" and step.module != "add" for step in spec.steps
    ) > 1:
        fail("SINGLE_ENTRY_REQUIRED", "拆票入场已关闭，请另建单票计划，分批退出可使用平仓规则")


def _protection_rules(spec):
    for step in spec.steps:
        guard = step.condition.managed_exit
        if guard and guard.protection:
            yield step.intent.position_step, guard
    # Unbound plan templates have no executable step until a position is added.
    management = getattr(spec, "management_rules", None)
    if management:
        for rule in management.rules:
            guard = rule.managed_exit
            if guard and guard.protection:
                yield None, guard


def uses_stop(spec):
    return any(s.initial_stop_v1 or s.capture_fixed_sl or
               (s.condition.scale and s.condition.scale.initial_stop_v1) for s in spec.steps) or any(
        guard.protection.atr_period for _, guard in _protection_rules(spec))


def rule_format(spec):
    if getattr(spec, "touch", False) or any(s.condition.scale and s.condition.scale.parts for s in spec.steps):
        return 13
    if any(s.condition.signal and s.condition.signal.trend_pending_v1 for s in spec.steps):
        return 11
    if any(s.condition.signal and s.condition.signal.points and s.condition.signal.multiplier
           for s in spec.steps):
        return 10
    if (any(s.condition.capture and s.condition.capture.entry_offset_v1 for s in spec.steps)
            or any(g.candle and g.candle.timeframe in ("H1", "M1") for _, g in _protection_rules(spec))):
        return 9
    return 8 if uses_stop(spec) else None


def check_stop_account(acct, spec, *, inherited=None, admission=True):
    legacy = {step.id: step.condition.capture.timeframe for step in spec.steps
              if step.condition.capture and step.condition.capture.protect_fill}
    seen = {(alias, frame, 1, 0, Decimal("0.3"), 14) for alias, frame in {**legacy, **(inherited or {})}.items()}
    for alias, guard in _protection_rules(spec):
        p = guard.protection
        if not p.once_at:
            continue
        frame = guard.candle.timeframe
        if frame == "M1" and acct.identity.get("environment") != "demo":
            fail("DEMO_POLICY", "M1 一次保护仅支持模拟账户")
        key = (alias, frame, p.once_at, p.offset, Decimal(p.atr) if p.atr else None, p.atr_period or 14)
        if admission and key in seen:
            fail("DUPLICATE_PROTECTION", "该持仓已设置相同的一次保护")
        seen.add(key)
    if uses_stop(spec) and acct.identity.get("environment") != "demo":
        fail("DEMO_POLICY", "K 线初始止损和自定义保护 ATR 暂仅供模拟账户验收")


def mode(spec):
    if not spec.steps or spec.attached or spec.external or spec.positions:
        return None
    first = spec.steps[0]
    if first.intent.action != "open":
        return None
    if first.condition.signal:
        return "signal"
    if spec.split_entry:
        return "split"
    if first.condition.capture:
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


def capture_estimate(db, acct, spec, step, at):
    """Illustrate the current trigger without freezing a future signal or sizing."""
    from .entry_signal import capture_sample
    from .inputs import candle_capture_sample
    from .order_target import budget_entry, contract

    source = step.condition.capture
    result = dict(step_id=step.id, module="entry", state="estimate", estimated_at=at)
    try:
        rule = contract(acct, step.intent)
        sample = capture_sample(step, rule, candle_capture_sample(db, source, at=at), estimate_at=at)
        if sample["reference_end"] != sample["current_bar_start"]:
            fail("ANALYSIS_INPUT_PENDING", "等待最新参考柱确认")
        if "entry_buffer" in sample:
            result["entry_buffer"] = sample["entry_buffer"]
        payload = {"price": sample["entry"], "sl": sample["initial_sl"]}
        if step.initial_stop_v1:
            from .candle_stop import display_stop
            payload["sl"] = display_stop(db, acct, step.intent.symbol, step.intent.order_type,
                                         rule, step.initial_stop_v1, step.stop_source, at)["sl"]
        elif step.capture_fixed_sl:
            payload["sl"] = step.capture_fixed_sl
        if source.trigger == "close":
            payload["order_type"] = step.intent.order_type.split("_")[0]
        result.update(reference_end=sample["reference_end"], price=payload["price"], stop=payload["sl"])
        result.update(budget_entry(acct, spec, step, payload, at))
    except CapabilityError as error:
        result["estimate_unavailable"] = error.code
    return result


def review(db, acct, row, *, estimate=True):
    from .initial import validate
    from .order_target import contract
    from .service import demo_only_capture

    revision, spec = latest(db, row)
    kind = mode(spec)
    if spec.entry_draft_v1:
        return dict(plan_id=row.id, version=row.version, digest=revision.digest, summary=revision.spec,
                    issues=["ENTRY_DRAFT_INCOMPLETE"], can_approve=False, can_start=False, waiting=[],
                    immediate=[], steps=[{"error":{"message":"请打开草稿，补齐并核验入场条件"}}])
    from .portions import queue_review
    result = dict(**queue_review(spec), plan_id=row.id, version=row.version, digest=revision.digest, issues=[], steps=[], immediate=[],
                  summary=revision.spec)
    try:
        from .workflow_actions import replacement
        if not kind or ((row.state != "draft" or row.approved_version is not None)
                        and not replacement(db,acct,row,spec)):
            fail("NOT_ENTRY_DRAFT", "请选择尚未批准的独立挂单、拆票或回撤捕捉草稿")
        at = now_ms()
        if spec.entry_due(at):
            fail("ENTRY_DEADLINE", "已超过入场期限")
        from .touch import admit
        admit(acct, spec)
        check_stop_account(acct,spec)
        if any(s.condition.signal and s.condition.signal.trend_pending_v1 for s in spec.steps):
            from .pending_capabilities import require_admission as require_rolling
            from .trend_pending import check_open_window
            require_rolling(acct, spec.steps[0], gtc=spec.touch)
            check_open_window(acct, spec, at)
        if minimum := rule_format(spec):
            from .workflow_actions import require_capability
            require_capability(db,minimum=minimum)
        from .managed_exit import verify_plan_trends
        verify_plan_trends(db, acct, spec, at)
        if kind in {"pending", "split", "signal"}:
            if kind == "signal":
                from .entry_quality import review as quality_review
                from .entry_signal import next_close, require_admission
                require_admission(db, acct, spec.steps[0])
                quality_review(db,acct,row.id,spec.steps[0],at)
                source = spec.steps[0].condition.signal
                if source.basis == "price" and source.multiplier:
                    from .entry_signal import verify_offset
                    verify_offset(db, source, at)
                if source.offset_atr_period is not None or (source.reference and source.reference.evidence):
                    from .workflow_actions import require_capability
                    require_capability(db, minimum=4 if source.reference and source.reference.evidence else 3)
                result["next_close"] = next_close(db, spec.steps[0], at, spec.entry_deadline)
            validate(db, acct, spec, at, result, configuration_only=True)
            if kind == "split":
                result["split_budget"] = {"status": "awaiting_snapshot"}
                if not set(blockers(acct, at)) - {"ACCOUNT_DISABLED", "TRADING_ALLOWED"}:
                    try:
                        result["split_budget"] = split_budget(acct, spec, at, execution=False)
                    except CapabilityError as error:
                        if error.code not in {"FX_QUOTE_STALE", "DEPENDENCY_PENDING", "ACCOUNT_RISK_UNKNOWN"}:
                            raise
                        result["split_budget"]["reason"] = error.code
        else:
            if demo_only_capture(acct, spec):
                fail("DEMO_POLICY", "M1 回撤捕捉目前仅可用于模拟账户")
            first = spec.steps[0]
            if first.condition.capture.trigger == "close":
                from .entry_signal import next_close
                result["next_close"] = next_close(db, first, at, spec.entry_deadline)
            rule = contract(acct, first.intent)
            if not Decimal(rule["lot_min"]) <= Decimal(first.intent.lots) <= Decimal(rule["lot_max"]):
                fail("LOT_STEP", "手数上限超出合约范围")
            if estimate and spec.schema_version == 2:
                result["steps"].append(capture_estimate(db, acct, spec, first, at))
            for step in spec.steps[1:]:
                if step.condition.scale:
                    from .scale_review import review as scale_review
                    result["steps"].append(scale_review(db,acct,spec,step,at))
                    continue
                from .boundaries import require
                require(db, acct, step)
                if trigger := step.condition.managed_exit:
                    result["steps"].append(dict(step_id=step.id, module=step.module, state="deferred",
                        trigger_kind=step.condition.kind, exit_condition=trigger.model_dump(exclude_none=True)))
                if (step.intent.position_step != first.id or step.intent.symbol != first.intent.symbol
                        or step.intent.rule_version != first.intent.rule_version or step.intent.price is not None
                        or step.intent.protection_policy != "bounded_risk_v1"
                        or (step.intent.sl is not None and Decimal(step.intent.sl) <= 0)):
                    fail("UNSUPPORTED_RULE", "成交后规则须绑定本次入场并保留止损")
        if spec.touch and result["steps"]:
            from .ticket_terms import capacity, minimum
            from .touch import allocate
            first = spec.steps[0]
            estimate_row = result["steps"][0]
            from .watch_policy import enabled as watch_enabled
            if watch_enabled(acct):
                from .domain import FRESH_MS

                quote = acct.snapshot.get("quotes", {}).get(first.intent.symbol) or {}
                if (blockers(acct, at) or acct.snapshot.get("reconcile_next_snapshot")
                        or not contract(acct, first.intent).get("trade_allowed")):
                    fail("REVIEW_CHANGED", "请等待账户和交易许可核实后重新审阅")
                if not 0 <= at - quote.get("observed_at", 0) <= FRESH_MS:
                    from .entry_session import closed
                    from .watch_policy import workflow_allowed
                    if (workflow_allowed(acct, spec.touch) and first.condition.signal
                            and first.condition.signal.trend_pending_v1 and closed(db, acct, first, at)):
                        result["deferred_entry"] = True
                        result["immediate"] = [i for i in result["immediate"] if i != first.id]
                    else:
                        fail("REVIEW_CHANGED", "请等待当前品种报价核实后重新审阅")
            if watch_enabled(acct) and (estimate_row.get("estimate_unavailable")
                                        or not estimate_row.get("worst_risk") or not estimate_row.get("trend")):
                fail("REVIEW_CHANGED", "当前投影或风险无法核实，请刷新后重新审阅")
            if lots := estimate_row.get("lots"):
                estimate_row["allocation"] = allocate(lots, spec.entry_policy.parts, contract(acct, first.intent))
                capacity(db,acct,len(estimate_row["allocation"]))
            elif first.intent.sizing=="fixed_lots_v1":
                capacity(db,acct,len(allocate(first.intent.lots,spec.entry_policy.parts,contract(acct,first.intent))))
            else:
                capacity(db,acct,1)
            if floor:=minimum(acct,first.intent.symbol):
                estimate_row["minimum_fee"]=str(floor)
                if estimate_row.get("estimate_unavailable") in {"RISK_LIMIT","SHARE_UNEXECUTABLE"}:
                    fail(estimate_row["estimate_unavailable"],"含逐票费用超出审批预算")
        if spec.opening_policy:
            from .opening_policy import estimates, verify
            verify(db, acct, spec, at)
            result["opening_estimates"] = estimates(acct, spec, at, db=db)
        from .references import check_approval
        check_approval(db, revision.spec)
    except CapabilityError as error:
        result["issues"].append(error.code)
        result["steps"].append({"step_id": spec.steps[0].id if spec.steps else "entry", "error": error.result()})
    from .supervision import unavailable
    if not result["issues"] and db.scalar(select(m.Command.id).where(
            m.Command.account_id == acct.id, m.Command.state == "unknown").limit(1)):
        result["issues"].append("RESULT_UNKNOWN")
        result["steps"].append({"error": {"message": "请先核对未确认的券商指令"}})
    result["can_approve"] = not result["issues"]
    result["can_start"] = bool(acct.enabled and not result["issues"]
                               and not unavailable(db, revision.spec, acct.id))
    result["waiting"] = list(blockers(acct, now_ms()))
    if kind in {"pending", "signal", "capture"} and not result["issues"]:
        from .entry_session import market_wait
        if reason := market_wait(db, acct, spec.steps[0], now_ms()):
            result["waiting"].insert(0, reason)
    return result


def split_budget(acct, spec, at, *, execution=True):
    from .equity import check_projected_loss
    from .group_risk import exposure
    from .initial import entry_exposure
    from .order_target import contract

    usd = native = margin = Decimal(0)
    for step in spec.steps[:2]:
        intent = step.intent
        rule = contract(acct, intent)
        payload = intent.model_dump(exclude_unset=True)
        if execution:
            check_intent(acct, payload, at, risk_limit=spec.max_account_risk_usd)
        risk, loss = entry_exposure(acct, intent, payload, rule, at)
        if risk > Decimal(intent.max_loss_usd):
            fail("RISK_LIMIT", f"{step.id} 含成交偏差的风险超过单笔上限")
        usd += risk
        native += loss
        margin += Decimal(intent.lots) * Decimal(rule["margin_per_lot"])
    if usd > Decimal(spec.max_account_risk_usd):
        fail("ACCOUNT_RISK_LIMIT", "两笔入场合计风险超过账户限额")
    if spec.group_budget_usd is not None and usd > Decimal(spec.group_budget_usd):
        fail("GROUP_RISK_LIMIT", "两笔入场合计风险超过组限额")
    existing, _ = exposure(acct, set(), at)
    if usd + existing > Decimal(spec.max_account_risk_usd):
        fail("ACCOUNT_RISK_LIMIT", "已有敞口与两笔入场的合计风险超过账户限额")
    if margin > Decimal(acct.snapshot["free_margin"]):
        fail("MARGIN_LIMIT", "两张票的预计保证金超过可用保证金")
    if execution:
        check_projected_loss(acct, native, at)
    return {"status": "estimated", "initial_risk_usd": format(usd, "f"),
            "account_risk_usd": format(usd + existing, "f"), "margin": format(margin, "f"),
            "currency": acct.identity["currency"]}


def check_split_entry(db, acct, plan, spec, step_id, at):
    from .domain import order_hash
    from .group_risk import exposure
    from .handoff import verified_order
    from .initial import entry_exposure
    from .order_target import contract

    first_step, remainder = spec.steps[:2]
    if first_step.intent.order_type not in {"buy", "sell"} and (
            not acct.snapshot.get("split_pending_expiry_v1")
            or not acct.snapshot.get("pending_expiry_receipt_v1")):
        fail("SPLIT_EXPIRY_UNAVAILABLE", "拆票挂单需要支持并核验两张票原生截止时间的 MT4 终端")
    if step_id == first_step.id:
        split_budget(acct, spec, at)
    elif step_id == remainder.id:
        first = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
            m.Command.version == plan.approved_version, m.Command.step_id == spec.steps[0].id))
        if not first or first.state != "succeeded" or acct.snapshot.get("reconcile_next_snapshot"):
            fail("DEPENDENCY_PENDING", "等待券商回执以及首张票的新快照")
        order = (first.result or {}).get("order") or {}
        state = db.get(m.ConditionState, (plan.id, plan.approved_version, first.step_id))
        position_id = state.evidence.get("position_id") if state else None
        pos = db.get(m.Position, position_id) if position_id else None
        if pos and pos.status == "open":
            active = {verified_order(db, acct, pos)["ticket"]}
        else:
            current = next((o for o in acct.snapshot["orders"] if o["ticket"] == order.get("ticket")), None)
            if not pos and current and current["status"] == "pending" and order_hash(current) == order_hash(order):
                active = {current["ticket"]}
            elif pos and pos.status == "closed":
                active = set()
            else:
                fail("SPLIT_FIRST_UNVERIFIED", "首张票已变更或未能核实，余量不会继续入场")
        if spec.group_budget_usd and active:
            _, grouped = exposure(acct, active, at)
            intent = remainder.intent
            remaining_risk, _ = entry_exposure(acct, intent, intent.model_dump(exclude_unset=True), contract(acct, intent), at)
            if grouped + remaining_risk > Decimal(spec.group_budget_usd):
                fail("GROUP_RISK_LIMIT", "首张票现有风险与余量合计超过组限额")


def approve(db, acct, q, *, ctx=None):
    from .service import event, plan, plan_view

    row = plan(db, acct, q.plan_id, lock=True)
    revision, spec = latest(db, row)
    if q.version != row.version or q.digest != revision.digest:
        fail("VERSION_CONFLICT", "计划已更新，请重新审阅")
    if row.approved_version == row.version and prepared(db, row):
        return plan_view(db, row)
    from .service import ensure_mutable
    ensure_mutable(db,acct)
    require_single_entry(spec)
    from .touch import admit
    admit(acct, spec)
    check = review(db, acct, row, estimate=False)
    if check["issues"]:
        error = check["steps"][-1]["error"]
        fail(check["issues"][0], error["message"])
    at = now_ms()
    from .watch_policy import enabled as watch_enabled
    if watch_enabled(acct):
        import hmac

        from .workflow_actions import reviewed_terms, signature
        expires = getattr(q, "expires", None) or getattr(q, "review_expires", None)
        token = getattr(q, "token", None) or getattr(q, "review_token", None)
        if (not ctx or not expires or expires <= at or not token or not hmac.compare_digest(
                token, signature(db, acct, ctx, row, reviewed_terms(acct, check), expires))):
            fail("REVIEW_CHANGED", "目标价、分票或风险已变化，请重新审阅")
    if row.approved_version:
        from .schemas import ApproveAndStart
        marker=db.get(m.PlanControl,row.id)
        if not isinstance(q,ApproveAndStart) and q.control_seq!=(marker.sequence if marker else 0):
            fail("VERSION_CONFLICT","值守状态已变化，请重新审阅")
        from .workflow_actions import record
        record(db,row,replaced=row.approved_version,add=None)
    check_stop_account(acct,spec)
    if minimum := rule_format(spec):
        from .workflow_actions import require_format
        require_format(db, minimum)
    signal = spec.steps[0].condition.signal
    if signal and (signal.offset_atr_period is not None or (signal.reference and signal.reference.evidence)):
        from .workflow_actions import require_format
        require_format(db, 4 if signal.reference and signal.reference.evidence else 3)
    if spec.opening_policy:
        from .workflow_actions import require_format
        minimum = 6 if spec.opening_policy_v3 else 5
        if spec.opening_policy_v3 and (not spec.opening_policy_v3.get("expected")
                                       or spec.opening_policy_v3["choice"].get("dispatch_until") is not None):
            minimum = 7
        require_format(db, minimum)
    basis = {}
    if spec.touch and watch_enabled(acct):
        trend = check["steps"][0].get("trend") or {}
        if "history_gaps" in trend:
            basis["history_gaps"] = trend["history_gaps"]
    revision.approved_at = at
    row.approved_version = row.version
    row.state = "approved"
    db.add(Preference(key=preference_key(row, row.version),
                      value={"mode": mode(spec), **basis, **({"watch_v1": True} if watch_enabled(acct) else {}), "started_at": None, "pending_policy": "opening_policy_v3" if spec.opening_policy_v3 else "opening_policy_v2" if spec.opening_policy else "review_on_touch_v1"}))
    db.flush()
    event(db, acct, "plan_approved", {"version": row.version, "digest": revision.digest,
          "approved_by": "mobile-session", "approval_channel": "session_csrf"}, plan_id=row.id)
    return plan_view(db, row)


def start(db, acct, row, spec, preparation):
    from .service import event, plan_view

    if row.state == "active":
        return plan_view(db, row)
    if spec.touch and acct.identity["environment"] == "live":
        from .watch_policy import live_watch
        if not live_watch(acct) or not acct.enabled:
            fail("TOUCH_UNAVAILABLE", "实盘触价值守授权或执行许可未开启")
    if row.state not in {"approved", "paused_entries", "stopped"}:
        fail("PLAN_STOPPED", "此计划无法启动值守")
    at = now_ms()
    if spec.entry_due(at):
        fail("ENTRY_DEADLINE", "已超过入场期限")
    if row.state == "stopped" and db.scalar(select(m.Command.id).where(m.Command.plan_id == row.id).limit(1)):
        fail("RECONCILIATION_REQUIRED", "请先核对旧指令")
    if spec.steps[0].condition.signal:
        if spec.steps[0].condition.signal.trend_pending_v1 and not preparation.value.get("started_at"):
            from .trend_pending import check_open_window
            check_open_window(acct, spec, at)
        from .entry_signal import require_admission
        require_admission(db, acct, spec.steps[0])
        from .entry_quality import require_grant
        require_grant(db,acct,spec.steps[0],at,row.id)
    if spec.opening_policy and not db.scalar(select(m.Command.id).where(
            m.Command.plan_id == row.id, m.Command.version == row.approved_version).limit(1)):
        from .opening_policy import verify
        if row.state != "approved" or preparation.value["started_at"] is not None:
            fail("OPENING_POLICY", "开市授权已暂停，请重新制定计划")
        verify(db, acct, spec, at)
        if spec.opening_policy_v3:
            from .opening_clock import anchor
            preparation.value={**preparation.value,"opening":anchor(acct,spec.opening_policy_v3,at)}
    if preparation.value["started_at"] is None:
        from .entry_signal import next_close
        next_close(db, spec.steps[0], at, spec.entry_deadline)
        preparation.value = {**preparation.value, "started_at": at}
    elif row.state in {"paused_entries", "stopped"}:
        from .entry_signal import next_close

        first = spec.steps[0]
        state = db.get(m.ConditionState, (row.id, row.approved_version, first.id))
        if state:
            evidence = state.evidence
            if (evidence.get("status") == "needs_review" or evidence.get("pending_bar") is not None or any(evidence.get(key) for key in
                    ("frozen_trigger", "triggered", "consumed", "filled", "ticket", "entry_skipped"))):
                fail("RECONCILIATION_REQUIRED", "已有信号或执行记录，请先核对，不能重新触发")
        next_close(db, first, at, spec.entry_deadline)
        if state and (first.condition.signal or first.condition.capture):
            state.evidence = {"status": "waiting", "cursor": at}
        preparation.value = {**preparation.value, "resumed_at": at}
    row.state = "active"
    event(db, acct, "plan_control", {"control": "activate", "version": row.approved_version}, plan_id=row.id)
    return plan_view(db, row)


def expire_unsent(db, acct, plan, spec, at):
    from .service import event

    if not spec.entry_due(at):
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
