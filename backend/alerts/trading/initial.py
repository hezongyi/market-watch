"""Register exactly one protected market entry with a freshly reviewed rule set."""
from decimal import Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from .domain import ACTIVE, FRESH_MS, check_intent, digest, fail
from .exits import check_exit_sizes
from .money import usd_tick_value
from .order_target import contract
from .supervision import require_runtime


def check_entry_risk(acct, spec, step, payload, at=None):
    """Worst executable price under the approved deviation must fit every budget."""
    if (payload.get("action","open")!="open" or step.module != "entry" or step.intent.action != "open"
            or step.intent.entry_policy in {"candle_capture_v1", "candle_capture_v2"}
            or (step.intent.sizing != "fixed_lots_v1" and spec.schema_version != 2)):
        return
    intent = step.intent
    rule = contract(acct, intent)
    at = at or now_ms()
    risk, _ = entry_exposure(acct, intent, payload, rule, at)
    if risk > Decimal(intent.max_loss_usd):
        fail("RISK_LIMIT", "含最大偏差的初始风险超过单笔风险上限")
    if spec.group_budget_usd is not None and risk > Decimal(spec.group_budget_usd):
        fail("GROUP_RISK_LIMIT", "含最大偏差的初始风险超过交易组限额")
    from .group_risk import exposure
    total, _ = exposure(acct, set(), at)
    if total + risk > Decimal(spec.max_account_risk_usd):
        fail("ACCOUNT_RISK_LIMIT", "含最大偏差的初始风险超过账户累计风险上限")


def entry_exposure(acct, intent, payload, rule, at):
    sign = 1 if intent.order_type.startswith("buy") else -1
    price = Decimal(payload.get("price", intent.price))
    deviation = Decimal(payload.get("max_deviation", intent.max_deviation))
    stop = Decimal(payload.get("sl", intent.sl))
    lots = Decimal(payload.get("lots", intent.lots))
    pending = payload.get("order_type", intent.order_type) not in {"buy", "sell"}
    adverse = price if pending else price + sign * deviation
    distance = sign * (adverse - stop)
    if distance <= 0:
        fail("PROTECTION_DISTANCE", "含最大偏差的入场仍须位于止损风险侧")
    units = distance / Decimal(rule["tick_size"]) * lots
    return units * usd_tick_value(acct, rule, at), units * Decimal(rule["tick_value"])


def refresh_entry_quote(db, acct, q):
    from .schemas import PlanSpec, SavePlan
    from .service import plan, plan_view, save_plan

    row = plan(db, acct, q.plan_id)
    if row.version != q.version:
        fail("VERSION_CONFLICT", "计划已更新，请重新审阅")
    if row.state != "draft" or row.approved_version is not None or db.scalar(
        select(m.Command.id).where(m.Command.plan_id == row.id).limit(1)
    ):
        fail("NOT_ENTRY_DRAFT", "仅可更新尚未批准和发单的草稿")
    revision = db.get(m.Revision, (row.id, row.version))
    spec = PlanSpec.model_validate(revision.spec)
    if not spec.steps:
        fail("NOT_ENTRY_DRAFT", "仅可更新未批准的市价入场草稿")
    first = spec.steps[0]
    order = first.intent
    if (spec.attached or spec.external or spec.positions or
            (spec.schema_version == 2 and first.module != "entry") or first.condition.kind != "immediate" or
            order.order_type not in {"buy", "sell"} or order.sizing != "fixed_lots_v1" or
            order.ticket or revision.approved_at is not None):
        fail("NOT_ENTRY_DRAFT", "仅可更新未批准的市价入场草稿")
    at = now_ms()
    if spec.entry_due(at):
        fail("ENTRY_DEADLINE", "已超过入场期限，可以归档草稿")
    quote = acct.snapshot.get("quotes", {}).get(order.symbol)
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE", "券商报价尚未更新，请稍后再试")
    reference = Decimal(quote["ask" if order.order_type == "buy" else "bid"])
    shift = reference - Decimal(order.price)
    leg_count = 2 if spec.split_entry else 1
    revised = []
    for step in revision.spec["steps"][:leg_count]:
        updated = dict(step["intent"])
        for field in ("price", "sl", "tp"):
            if updated.get(field) is not None and Decimal(updated[field]) > 0:
                level = Decimal(updated[field]) + shift
                if level <= 0:
                    fail("PROTECTION_DISTANCE", "使用新报价后保护价无效")
                updated[field] = format(level, "f")
        check_intent(acct, updated, at, risk_limit=spec.max_account_risk_usd, preview_only=True)
        revised.append({**step, "intent": updated})
    if not shift:
        return plan_view(db, row)
    body = {**revision.spec, "steps": [*revised, *revision.spec["steps"][leg_count:]]}
    return save_plan(db, acct, SavePlan(account_id=acct.id, plan_id=row.id,
                                      expected_version=row.version, idempotency_key=q.idempotency_key, spec=body))


def review_budget(acct, spec, entry, rule, at):
    """Assess independent limits even if a weekend portfolio snapshot is unavailable."""
    from .group_risk import size
    from .order_target import budget_entry

    intent = entry.intent
    payload = intent.model_dump()
    fixed = intent.sizing == "fixed_lots_v1"
    try:
        if (not acct.observed_at or not 0 <= at - acct.observed_at <= FRESH_MS
                or not 0 <= at - acct.snapshot.get("captured_at", 0) <= FRESH_MS
                or not acct.snapshot.get("complete") or "orders" not in acct.snapshot):
            # A stale portfolio cannot prove either available capacity or exhaustion.
            fail("ACCOUNT_RISK_UNKNOWN", "账户敞口待执行前复核")
        if fixed:
            check_entry_risk(acct, spec, entry, payload, at)
        return budget_entry(acct, spec, entry, payload, at)
    except CapabilityError as error:
        if error.code not in {"ACCOUNT_RISK_UNKNOWN", "FX_QUOTE_STALE"}:
            raise
        reason = error.code
    if fixed:
        check_exit_sizes(spec, entry.id, Decimal(intent.lots), rule)
    try:
        unit, _ = entry_exposure(acct, intent, {**payload, "lots": "1"}, rule, at)
    except CapabilityError as error:
        if error.code != "FX_QUOTE_STALE":
            raise
        return {"estimate_unavailable": error.code, **({"lots": intent.lots} if fixed else {})}
    available = min(Decimal(intent.max_loss_usd), Decimal(spec.max_account_risk_usd),
                    Decimal(spec.group_budget_usd or intent.max_loss_usd))
    lots = size(rule, available, unit, Decimal(intent.lots), not fixed)
    check_exit_sizes(spec, entry.id, lots, rule)
    return dict(lots=format(lots, "f"), worst_risk=format(lots * unit, "f"), estimate_basis=reason)


def validate(db,acct,spec,at,result, *, configuration_only=False):
    from .managed_exit import candles, candles_covering, supported, trend_price
    first=spec.steps[0]
    order=first.intent
    if (spec.attached or first.module!="entry" or (first.condition.kind!="immediate" and not (configuration_only and first.condition.signal)) or
            order.action!="open" or order.order_type not in {"buy","sell","buy_limit","sell_limit","buy_stop","sell_stop"}
            or (order.sizing!="fixed_lots_v1" and (not configuration_only or (not spec.touch and not spec.entry_deadline)
                or (order.order_type in {"buy", "sell"} and not first.condition.signal)))
            or first.trigger or first.targets or order.position_step):
        fail("ENTRY_REQUIRED","请选择一笔带止损的市价或挂单入场，或绑定已有持仓")
    if spec.entry_due(at):
        fail("ENTRY_DEADLINE","已超过入场期限")
    pending_entry = order.order_type not in {"buy", "sell"}
    entry_side = order.order_type.split("_", 1)[0]
    if pending_entry and (not spec.touch and not spec.entry_deadline):
        fail("ENTRY_DEADLINE", "挂单入场必须设置入场截止时间")
    if pending_entry and not spec.touch:
        capability = "pending_expiry_v1" if order.order_type == "sell_stop" else "split_pending_expiry_v1"
        if not acct.snapshot.get(capability) or not acct.snapshot.get("pending_expiry_receipt_v1"):
            fail("PENDING_EXPIRY_UNVERIFIED", "当前 MT4 桥接尚不能核验券商原生挂单到期时间")
    if not configuration_only:
        if db.scalar(select(m.Command.id).where(m.Command.account_id==acct.id,m.Command.state.in_(ACTIVE))):
            fail("RECONCILIATION_REQUIRED","请先核对未完成指令")
        require_runtime(db,spec.model_dump(),acct.id)
        check_intent(acct,order.model_dump(exclude_unset=True),at,risk_limit=spec.max_account_risk_usd)
        check_entry_risk(acct, spec, first, order.model_dump(exclude_unset=True), at)
    rule=contract(acct,order)
    opening = spec.steps[:2] if spec.split_entry else [first]
    for entry in opening:
        intent = entry.intent
        if entry.condition.signal and entry.condition.signal.trend_pending_v1:
            from .trend_pending import estimate as rolling_estimate
            result["steps"].append(rolling_estimate(db, acct, spec, entry, at))
            result["immediate"].append(entry.id)
            continue
        if entry.initial_stop_v1:
            from .candle_stop import estimate as estimate_stop
            from .domain import check_order_grid
            if not configuration_only:
                fail("ENTRY_REQUIRED","动态止损须使用入场值守")
            check_order_grid(intent.model_dump(exclude_none=True),rule)
            if intent.tp and Decimal(intent.tp) and (Decimal(intent.tp)-Decimal(intent.price))*(1 if intent.order_type.startswith("buy") else -1)<=0:
                fail("PROTECTION_DISTANCE","止盈须在获利侧")
            if intent.sizing=="fixed_lots_v1":
                check_exit_sizes(spec,entry.id,Decimal(intent.lots),rule)
            result["immediate"].append(entry.id)
            result["steps"].append(dict(step_id=entry.id,module="entry",state="estimate",tp=intent.tp,
                price=intent.price,order_type=intent.order_type,initial_stop_v1=entry.initial_stop_v1.model_dump(),
                **estimate_stop(db,acct,spec,entry,at)))
            continue
        if configuration_only:
            from .domain import check_order_grid

            check_order_grid(intent.model_dump(exclude_unset=True), rule)
            price, stop = Decimal(intent.price), Decimal(intent.sl)
            sign = 1 if intent.order_type.startswith("buy") else -1
            if (price - stop) * sign <= 0 or (intent.tp is not None and Decimal(intent.tp) != 0
                    and (Decimal(intent.tp) - price) * sign <= 0):
                fail("PROTECTION_DISTANCE", "止损和止盈须位于入场价的正确一侧")
        estimate = {"lots": intent.lots}
        fixed_review = configuration_only and spec.schema_version == 2 and not spec.split_entry and intent.sizing == "fixed_lots_v1"
        if configuration_only and not spec.split_entry and (fixed_review or intent.sizing == "risk_budget_usd_v1"):
            estimate = review_budget(acct, spec, entry, rule, at)
        elif intent.sizing == "risk_budget_usd_v1":
            from .order_target import budget_entry
            estimate = budget_entry(acct, spec, entry, intent.model_dump(), at)
        else:
            check_exit_sizes(spec,entry.id,Decimal(intent.lots),rule)
        result["immediate"].append(entry.id)
        result["steps"].append(dict(step_id=entry.id,module="entry",state="pending" if pending_entry else "immediate",
            stop=intent.sl,tp=intent.tp,price=intent.price,order_type=intent.order_type,**estimate))
    entry_ids = {step.id for step in opening}
    adds={s.id for s in spec.steps if s.module=="add" and not s.condition.scale}
    if adds:
        if not spec.group_budget_usd or not spec.max_adds:
            fail("ADD_CONFIGURATION","请设置加仓次数与组风险限额")
        if not configuration_only:
            distance=abs(Decimal(order.price)-Decimal(order.sl))+Decimal(order.max_deviation)
            worst=distance/Decimal(rule["tick_size"])*usd_tick_value(acct,rule,at)*Decimal(order.lots)
            if worst>Decimal(spec.group_budget_usd):
                fail("GROUP_RISK_LIMIT","含最大偏差的初始风险超过组限额")
    for step in spec.steps[len(opening):]:
        if step.condition.scale:
            from .scale_review import review as scale_review
            result["steps"].append(scale_review(db,acct,spec,step,at))
            continue
        intent=step.intent
        if (step.module=="entry" or not supported(step)
                or intent.symbol!=order.symbol or intent.rule_version!=order.rule_version):
            fail("UNSUPPORTED_RULE","入场后的规则须绑定同一合约和明确到价条件")
        if step.targets:
            if (step.module!="exit" or step.trigger not in entry_ids or step.intent.position_step!=step.trigger
                    or step.after or (not spec.split_entry and not step.portions and set(step.targets)!=(entry_ids | adds))
                    or (spec.split_entry and (not step.exit_scope or not set(step.targets) <= entry_ids | adds))
                    or not (step.portions or intent.original_fraction or intent.close_remaining or step.target_lots)):
                fail("GROUP_SCOPE","请明确本次入场及加仓的全部退出目标")
        elif step.module=="add":
            if (step.trigger not in entry_ids or intent.position_step or intent.order_type!=entry_side or not spec.add_deadline
                    or at>=spec.add_deadline or not spec.max_adds or not spec.group_budget_usd
                    or (Decimal(intent.price)-Decimal(intent.sl))*(1 if intent.order_type=="buy" else -1)<=0):
                fail("ADD_CONFIGURATION","请核对同向加仓条件、止损、期限和额度")
            lots=Decimal(intent.lots)
            if not Decimal(rule["lot_min"])<=lots<=Decimal(rule["lot_max"]) or lots%Decimal(rule["lot_step"]):
                fail("LOT_STEP","加仓手数不符合合约限制")
            if intent.sizing=="fixed_lots_v1":
                check_exit_sizes(spec,step.id,Decimal(intent.lots),rule)
        elif step.trigger or intent.position_step not in entry_ids:
            fail("INCOMPLETE_SCOPE","请绑定本次入场")
        elif step.module=="exit" and not (intent.original_fraction or intent.close_remaining or intent.lots):
            fail("UNSUPPORTED_RULE","请按原仓比例或全部余仓退出")
        if intent.sl and Decimal(intent.sl)%Decimal(rule["tick_size"]):
            fail("PRICE_STEP","止损价不符合合约精度")
        if intent.tp and Decimal(intent.tp)%Decimal(rule["tick_size"]):
            fail("PRICE_STEP","止盈价不符合合约精度")
        if trigger := step.condition.managed_exit:
            if trigger.candle:
                bars = (candles_covering(db, trigger.candle, intent.symbol, at, trigger.points[0].start)
                    if trigger.points else candles(db, trigger.candle, intent.symbol, at, 1))
                if trigger.points:
                    trend_price(bars, trigger.points)
            if trigger.execute_at and (at>=trigger.execute_at or spec.management_due(trigger.execute_at)):
                fail("EXIT_WINDOW_MISSED", "指定退出时间必须在批准后的管理期限内")
        result["steps"].append(dict(step_id=step.id,module=step.module,state="deferred",
            alias=step.trigger or intent.position_step,stop=intent.sl,lots=intent.lots))


def review(db,acct,spec,at,result):
    try:
        validate(db,acct,spec,at,result)
    except CapabilityError as err:
        result["issues"].append(err.code)
    if not result["issues"]:
        result["review_digest"]=digest(result)
    return result


def activate(db,acct,plan,revision,spec,check):
    from .schemas import SubmitCommand
    from .service import event, plan_view, submit_command

    plan.approved_version=plan.version
    plan.state="active"
    revision.approved_at=now_ms()
    db.flush()
    event(db,acct,"plan_applied",check,plan_id=plan.id)
    submit_command(db,acct,SubmitCommand(account_id=acct.id,plan_id=plan.id,version=plan.version,
        step_id=spec.steps[0].id,idempotency_key="entry:"+plan.id+":"+str(plan.version)))
    return plan_view(db,plan)
