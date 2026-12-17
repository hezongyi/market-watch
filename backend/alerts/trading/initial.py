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
    if (step.module != "entry" or step.intent.action != "open"
            or step.intent.entry_policy == "candle_capture_v1"
            or step.intent.sizing != "fixed_lots_v1"):
        return
    intent = step.intent
    rule = contract(acct, intent)
    at = at or now_ms()
    sign = 1 if intent.order_type.startswith("buy") else -1
    price = Decimal(payload.get("price", intent.price))
    deviation = Decimal(payload.get("max_deviation", intent.max_deviation))
    stop = Decimal(payload.get("sl", intent.sl))
    lots = Decimal(payload.get("lots", intent.lots))
    pending = intent.order_type not in {"buy", "sell"}
    adverse = price if pending else price + sign * deviation
    distance = sign * (adverse - stop)
    if distance <= 0:
        fail("PROTECTION_DISTANCE", "含最大偏差的入场仍须位于止损风险侧")
    risk = distance / Decimal(rule["tick_size"]) * usd_tick_value(acct, rule, at) * lots
    if risk > Decimal(intent.max_loss_usd):
        fail("RISK_LIMIT", "含最大偏差的初始风险超过单笔风险上限")
    if spec.group_budget_usd is not None and risk > Decimal(spec.group_budget_usd):
        fail("GROUP_RISK_LIMIT", "含最大偏差的初始风险超过交易组限额")
    from .group_risk import exposure
    total, _ = exposure(acct, set(), at)
    if total + risk > Decimal(spec.max_account_risk_usd):
        fail("ACCOUNT_RISK_LIMIT", "含最大偏差的初始风险超过账户累计风险上限")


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
    first = spec.steps[0]
    order = first.intent
    if (spec.attached or spec.external or spec.positions or
            (spec.schema_version == 2 and first.module != "entry") or first.condition.kind != "immediate" or
            order.order_type not in {"buy", "sell"} or order.sizing != "fixed_lots_v1" or
            order.ticket or revision.approved_at is not None):
        fail("NOT_ENTRY_DRAFT", "仅可更新未批准的市价入场草稿")
    at = now_ms()
    if at >= min(spec.entry_deadline or spec.expires_at, spec.expires_at):
        fail("ENTRY_DEADLINE", "已超过入场期限，可以归档草稿")
    quote = acct.snapshot.get("quotes", {}).get(order.symbol)
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE", "券商报价尚未更新，请稍后再试")
    reference = Decimal(quote["ask" if order.order_type == "buy" else "bid"])
    shift = reference - Decimal(order.price)
    updated = dict(revision.spec["steps"][0]["intent"])
    for field in ("price", "sl", "tp"):
        if updated.get(field) is not None and Decimal(updated[field]) > 0:
            level = Decimal(updated[field]) + shift
            if level <= 0:
                fail("PROTECTION_DISTANCE", "使用新报价后保护价无效")
            updated[field] = format(level, "f")
    check_intent(acct, updated, at, risk_limit=spec.max_account_risk_usd, preview_only=True)
    if not shift:
        return plan_view(db, row)
    body = {**revision.spec, "steps": [{**revision.spec["steps"][0], "intent": updated},
                                      *revision.spec["steps"][1:]]}
    return save_plan(db, acct, SavePlan(account_id=acct.id, plan_id=row.id,
                                      expected_version=row.version, idempotency_key=q.idempotency_key, spec=body))


def validate(db,acct,spec,at,result, *, configuration_only=False):
    first=spec.steps[0]
    order=first.intent
    if (spec.attached or first.module!="entry" or first.condition.kind!="immediate" or
            order.action!="open" or order.order_type not in {"buy","sell","buy_limit","sell_limit","buy_stop","sell_stop"}
            or order.sizing!="fixed_lots_v1"
            or first.trigger or first.targets or order.position_step):
        fail("ENTRY_REQUIRED","请选择一笔带止损的市价或挂单入场，或绑定已有持仓")
    if at>=min(spec.entry_deadline or spec.expires_at,spec.expires_at):
        fail("ENTRY_DEADLINE","已超过入场期限")
    pending_entry = order.order_type not in {"buy", "sell"}
    if pending_entry and not spec.entry_deadline:
        fail("ENTRY_DEADLINE", "挂单入场必须设置入场截止时间")
    if not configuration_only:
        if db.scalar(select(m.Command.id).where(m.Command.account_id==acct.id,m.Command.state.in_(ACTIVE))):
            fail("RECONCILIATION_REQUIRED","请先核对未完成指令")
        require_runtime(db,spec.model_dump(),acct.id)
        check_intent(acct,order.model_dump(exclude_unset=True),at,risk_limit=spec.max_account_risk_usd)
        check_entry_risk(acct, spec, first, order.model_dump(exclude_unset=True), at)
    rule=contract(acct,order)
    if configuration_only:
        from .domain import check_order_grid

        check_order_grid(order.model_dump(exclude_unset=True), rule)
        entry, sl = Decimal(order.price), Decimal(order.sl)
        sign = 1 if order.order_type.startswith("buy") else -1
        if (entry - sl) * sign <= 0 or (order.tp and Decimal(order.tp)
                and (Decimal(order.tp) - entry) * sign <= 0):
            fail("PROTECTION_DISTANCE", "止损和止盈须位于入场价的正确一侧")
    check_exit_sizes(spec,first.id,Decimal(order.lots),rule)
    adds={s.id for s in spec.steps if s.module=="add"}
    if adds:
        if not spec.group_budget_usd or not spec.max_adds:
            fail("ADD_CONFIGURATION","请设置加仓次数与组风险限额")
        if not configuration_only:
            distance=abs(Decimal(order.price)-Decimal(order.sl))+Decimal(order.max_deviation)
            worst=distance/Decimal(rule["tick_size"])*usd_tick_value(acct,rule,at)*Decimal(order.lots)
            if worst>Decimal(spec.group_budget_usd):
                fail("GROUP_RISK_LIMIT","含最大偏差的初始风险超过组限额")
    result["immediate"].append(first.id)
    result["steps"].append(dict(step_id=first.id,module="entry",state="pending" if pending_entry else "immediate",lots=order.lots,
        stop=order.sl,price=order.price,order_type=order.order_type))
    for step in spec.steps[1:]:
        intent=step.intent
        if (step.module=="entry" or step.condition.kind not in {"at_or_above","at_or_below"}
                or intent.symbol!=order.symbol or intent.rule_version!=order.rule_version):
            fail("UNSUPPORTED_RULE","入场后的规则须绑定同一合约和明确到价条件")
        if step.targets:
            if (step.module!="exit" or step.trigger!=first.id or step.intent.position_step!=first.id
                    or step.after or set(step.targets)!={first.id,*adds} or len(step.targets)!=len(adds)+1
                    or not (intent.original_fraction or intent.close_remaining)):
                fail("GROUP_SCOPE","请明确本次入场及加仓的全部退出目标")
        elif step.module=="add":
            if (step.trigger!=first.id or intent.position_step or intent.order_type!=order.order_type or not spec.add_deadline
                    or at>=spec.add_deadline or not spec.max_adds or not spec.group_budget_usd
                    or (Decimal(intent.price)-Decimal(intent.sl))*(1 if intent.order_type=="buy" else -1)<=0):
                fail("ADD_CONFIGURATION","请核对同向加仓条件、止损、期限和额度")
            lots=Decimal(intent.lots)
            if not Decimal(rule["lot_min"])<=lots<=Decimal(rule["lot_max"]) or lots%Decimal(rule["lot_step"]):
                fail("LOT_STEP","加仓手数不符合合约限制")
            if intent.sizing=="fixed_lots_v1":
                check_exit_sizes(spec,step.id,Decimal(intent.lots),rule)
        elif step.trigger or intent.position_step!=first.id:
            fail("INCOMPLETE_SCOPE","请绑定本次入场")
        elif step.module=="exit" and not (intent.original_fraction or intent.close_remaining):
            fail("UNSUPPORTED_RULE","请按原仓比例或全部余仓退出")
        if intent.sl and Decimal(intent.sl)%Decimal(rule["tick_size"]):
            fail("PRICE_STEP","止损价不符合合约精度")
        result["steps"].append(dict(step_id=step.id,module=step.module,state="deferred",
            alias=first.id,stop=intent.sl,lots=intent.lots))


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
