"""Quote-side sizing and group exposure for approved, one-shot scale-ins."""
from decimal import ROUND_DOWN
from decimal import Decimal as D

from sqlalchemy import select

from ..storage import now_ms
from . import models as m
from .domain import FRESH_MS, check_intent, fail
from .handoff import verified_order
from .market_basis import level_quote
from .money import usd_tick_value
from .order_target import contract, managed_pending
from .position_watch import level_observation
from .revisions import level_details, owner


def size(rule, available, unit, cap, dynamic):
    if unit <= 0 or available <= 0 or cap <= 0:
        fail("GROUP_RISK_LIMIT", "没有可用加仓额度")
    step = D(rule["lot_step"])
    lots = cap
    if dynamic:
        lots = (min(available / unit, cap, D(rule["lot_max"])) / step).to_integral_value(rounding=ROUND_DOWN) * step
    if dynamic and lots < D(rule["lot_min"]):
        fail("GROUP_RISK_LIMIT", "可用加仓额度不足最小手数")
    if lots * unit > available:
        fail("GROUP_RISK_LIMIT", "固定手数超过可用风险额度")
    if not D(rule["lot_min"]) <= lots <= D(rule["lot_max"]) or lots % step:
        fail("LOT_STEP", "加仓量不满足最小手数或步长")
    return lots


def exposure(acct, group_tickets, at):
    contracts = {r["symbol"]:r for r in acct.snapshot["instruments"]}
    from .money import frozen_exposure
    total, grouped = frozen_exposure(), D(0)
    seen = set()
    for order in acct.snapshot["orders"]:
        rule = contracts.get(order["symbol"]) or order.get("valuation")
        if (order["ticket"] in seen or not rule or D(order["sl"]) <= 0 or D(rule["tick_size"]) <= 0
                or D(rule["tick_value"]) <= 0):
            fail("ACCOUNT_RISK_UNKNOWN", "请先核对全部持仓及挂单的身份、合约及止损")
        seen.add(order["ticket"])
        sign = 1 if order["order_type"].startswith("buy") else -1
        distance = max(D(0), sign * (D(order["open_price"]) - D(order["sl"])))
        loss = distance * D(order["lots"]) * usd_tick_value(acct, rule, at) / D(rule["tick_size"])
        from .money import reserved_fee
        loss += reserved_fee(acct,order,at)
        total += loss
        if order["ticket"] in group_tickets:
            grouped += loss
    if not group_tickets <= seen:
        fail("POSITION_CHANGED", "无法确认交易组当前持仓")
    return total, grouped


def evaluate(db, acct, plan, spec, step, *, preview=False, dispatched=None):
    at = now_ms()
    intent = step.intent
    positions=dict(spec.positions)
    if not preview and step.trigger and step.trigger not in positions:
        state=db.get(m.ConditionState,(plan.id,plan.approved_version,step.trigger))
        if state and state.evidence.get("position_id") and not state.evidence.get("transferred_to"):
            positions[step.trigger]=state.evidence["position_id"]
    curve = step.condition.kind == "boundary_v1"
    if (not step.trigger or step.trigger not in positions or not spec.group_budget_usd or not spec.max_adds
            or step.targets or not spec.add_deadline or (not curve and (step.condition.kind not in {"at_or_above","at_or_below"}
            or step.condition.source not in {"mt4_r_v1","mt4_exit_v1"}))):
        fail("ADD_CONFIGURATION", "加仓需要明确的持仓、到价条件、截止时间、次数及组预算")
    if at >= spec.bounded(spec.add_deadline):
        fail("ADD_EXPIRED", "加仓已截止")
    pos = db.get(m.Position,positions[step.trigger])
    grant = owner(db,acct,pos.id) if pos else None
    if (not grant or pos.account_id != acct.id or (not preview and
            (grant.plan_id != plan.id or grant.version != plan.approved_version))):
        fail("MANAGEMENT_CONFLICT", "触发仓已不归当前计划管理")
    group = db.get(m.TradingGroup,pos.group_id)
    if intent.symbol != group.symbol or intent.order_type != group.direction or intent.order_type not in {"buy","sell"}:
        fail("INCOMPATIBLE_POSITION", "加仓品种和方向必须与原仓一致")
    if group.adds >= spec.max_adds:
        fail("ADD_LIMIT", "加仓次数已用完")
    members = list(db.scalars(select(m.Position).where(m.Position.account_id == acct.id,
        m.Position.group_id == group.id, m.Position.status != "closed")))
    settings = {"max_adds":spec.max_adds,"group_budget_usd":spec.group_budget_usd}
    if group.budget != settings and (not preview or any(p.id not in spec.positions.values() for p in members)):
        fail("GROUP_BUDGET_CHANGED", "交易组额度或管理范围已变化")
    orders = {p.id:verified_order(db,acct,p) for p in members}
    if pos.id not in orders:
        fail("POSITION_CLOSED", "加仓依据已平仓")
    ticket = orders[pos.id]
    rule = contract(acct,intent)
    quote = acct.snapshot["quotes"].get(intent.symbol)
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE","等待最新执行报价")
    sign = 1 if group.direction == "buy" else -1
    protected = sign * (D(ticket["sl"]) - D(pos.anchor["open_price"])) >= 0
    if curve:
        from .boundaries import observe
        from .references import check_approval

        hit = False
        if not preview:
            check_approval(db, spec.model_dump())
            hit = protected and bool(observe(db,acct,plan,step,pos.anchor,at))
            if hit:
                level_quote(db,acct,step,None,at)
    else:
        hit = bool(level_observation(pos.anchor, level_quote(db, acct, step, quote, at), step.condition)) and (
            protected or not step.requires_break_even)
    if not hit and not preview:
        fail("CONDITION_REQUIRED", "加仓触发条件或保本前置条件未满足")
    total, grouped = exposure(acct,{p.ticket for p in members},at)
    available = min(D(intent.max_loss_usd), D(spec.group_budget_usd)-grouped, D(spec.max_account_risk_usd)-total)
    available = available.quantize(D("0.0000000001"), rounding=ROUND_DOWN)
    reference = quote["ask" if sign == 1 else "bid"] if hit else intent.price
    if dispatched:
        reference = dispatched["price"]
    adverse = D(reference)+sign*D(intent.max_deviation)
    distance = (adverse-D(intent.sl))*sign
    if sign*(D(reference)-D(intent.sl)) <= 0:
        fail("PROTECTION_DISTANCE","加仓止损必须位于风险侧")
    unit = distance / D(rule["tick_size"]) * usd_tick_value(acct,rule,at)
    lots = size(rule, available, unit, D(intent.lots), intent.sizing=="risk_budget_usd_v1")
    payload = intent.model_dump(mode="json",exclude_unset=True)
    payload.update(price=reference,lots=format(lots,"f"),max_loss_usd=format(available,"f"))
    if hit:
        check_intent(acct,payload,at,risk_limit=spec.max_account_risk_usd)
        from .equity import check_change
        check_change(acct,intent.model_copy(update={"lots":payload["lots"]}),None,adverse,rule,at)
    if dispatched and (D(dispatched["lots"]) > lots or D(dispatched["max_loss_usd"]) > available):
        fail("GROUP_RISK_LIMIT", "派发前可用额度已变化")
    return payload, dict(step_id=step.id,rule_id=step.rule_id,module="add",alias=step.trigger,
        group_id=group.id,adds=group.adds,budget=settings,previous_budget=group.budget,
        protected=protected,requires_break_even=step.requires_break_even,
        state="immediate" if hit else "waiting",lots=payload["lots"],stop=intent.sl,
        account_risk=format(total,"f"),group_risk=format(grouped,"f"),available=payload["max_loss_usd"],
        worst_risk=format(lots*unit,"f"), **level_details(pos.anchor,step))


def check_dispatch(db, acct, plan, cmd, spec):
    if spec.steps and spec.steps[0].condition.capture and cmd.payload.get("action") in {"open", "modify"}:
        from .order_target import budget_entry
        live = next((o for o in acct.snapshot["orders"] if o["ticket"] == cmd.payload.get("ticket")), None)
        if cmd.payload["action"] == "modify" and not live:
            fail("POSITION_CHANGED", "等待挂单核对")
        available = budget_entry(acct, spec, spec.steps[0], cmd.payload, now_ms(), replacing=live)
        if D(available["lots"]) < D(live["lots"] if live else cmd.payload["lots"]):
            fail("ACCOUNT_RISK_LIMIT", "可用额度不足")
        return
    step = next((s for s in spec.steps if s.id==cmd.step_id and s.module=="add"),None)
    if step:
        evaluate(db,acct,plan,spec,step,dispatched=cmd.payload)
    elif spec.group_budget_usd:
        entry = next((s for s in spec.steps if s.id==cmd.step_id and s.module=="entry"), None)
        if not entry and spec.steps and (managed_pending(spec.steps[0]) or spec.steps[0].capture_fixed_sl):
            from .order_target import entry_command
            if getattr(entry_command(db,plan.id,cmd.version,spec.steps[0].id), "id", None) == cmd.id:
                entry=spec.steps[0]
        if entry:
            from .initial import check_entry_risk
            check_entry_risk(acct, spec, entry, cmd.payload, now_ms())
        else:
            intent=next(s.intent for s in spec.steps if s.id==cmd.step_id)
            rule=contract(acct,intent)
            distance=abs(D(cmd.payload["price"])-D(cmd.payload["sl"]))+D(cmd.payload["max_deviation"])
            worst=distance/D(rule["tick_size"])*usd_tick_value(acct,rule,now_ms())*D(cmd.payload["lots"])
            if worst>D(spec.group_budget_usd) or D(cmd.payload["max_loss_usd"])>D(spec.group_budget_usd):
                fail("GROUP_RISK_LIMIT","派发前首仓风险超出交易组限额")
    else:
        entry = next((s for s in spec.steps if s.id==cmd.step_id and s.module=="entry"), None)
        if entry:
            from .initial import check_entry_risk
            check_entry_risk(acct, spec, entry, cmd.payload, now_ms())


def verify_fill(db, acct, cmd, spec, ticket, risk):
    """Reprice existing members at receipt time, even if the new fill is already visible."""
    if not spec.get("group_budget_usd") or spec.get("schema_version")!=2:
        return
    run = db.scalar(select(m.RuleRun).where(m.RuleRun.account_id==acct.id, m.RuleRun.command_id==cmd.id))
    if not run:
        fail("GROUP_RISK_UNKNOWN","缺少执行依据")
    if spec.get("split_entry") or cmd.payload.get("gtc"):
        from .reconciliation import split_exposure_tickets

        commands = list(db.scalars(select(m.Command).where(m.Command.account_id == acct.id,
            m.Command.plan_id == cmd.plan_id, m.Command.version == cmd.version)))
        tickets = split_exposure_tickets(commands, acct.snapshot) - {ticket}
        risk += exposure(acct, tickets, now_ms())[1]
    elif run.position_id:
        members = list(db.scalars(select(m.Position).where(m.Position.account_id==acct.id,
            m.Position.group_id==run.target_id,m.Position.status!="closed")))
        tickets = {verified_order(db,acct,pos)["ticket"] for pos in members}
        if len(tickets)!=len(members) or ticket in tickets or not members:
            fail("GROUP_RISK_UNKNOWN","无法确认交易组持仓")
        scale = run.evidence.get("scale") or {}
        if scale.get("batch"):
            row=db.get(m.ConditionState,(cmd.plan_id,cmd.version,scale["parent"]))
            if not row:
                fail("GROUP_RISK_UNKNOWN","加仓批次缺失")
            live={o["ticket"] for o in acct.snapshot["orders"]}
            tickets |= {leg["pending"]["ticket"] for leg in row.evidence["batch"]["legs"]
                        if leg.get("pending") and leg["pending"]["ticket"] in live} - {ticket}
        risk += exposure(acct,tickets,now_ms())[1]
    if risk > D(spec["group_budget_usd"]):
        fail("GROUP_RISK_LIMIT","实际成交后超过交易组风险限额")
