"""Freeze a reviewed exit's participants before registering any child command."""
from decimal import Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from .domain import digest, fail
from .exits import fractional_lots
from .order_target import contract
from .position_watch import level_observation
from .revisions import level_details, owner
from .service import event


def preview(db, acct, spec, step, anchors, orders, at):
    alias = step.trigger
    if (step.module != "exit" or not (step.intent.close_remaining or step.intent.original_fraction) or not step.targets or
            len(set(step.targets)) != len(step.targets) or alias not in spec.positions
            or step.intent.position_step != alias or alias not in step.targets
            or step.condition.kind not in {"at_or_above","at_or_below"} or step.after):
        fail("GROUP_SCOPE", "整组退出须明确列出触发仓及每笔退出目标")
    reference = db.get(m.Position,spec.positions[alias])
    group = reference.group_id
    if reference.anchor["symbol"] != step.intent.symbol:
        fail("INCOMPATIBLE_POSITION", "退出合约不匹配")
    rule = contract(acct,step.intent)
    existing = {p.id for p in db.scalars(select(m.Position).where(m.Position.account_id==acct.id,
        m.Position.group_id==group,m.Position.status!="closed"))}
    future = {s.id for s in spec.steps if s.module=="add" and s.trigger in spec.positions and
              db.get(m.Position,spec.positions[s.trigger]).group_id==group}
    targets = {spec.positions[k] for k in step.targets if k in spec.positions}
    if targets!=existing or set(step.targets)-spec.positions.keys()!=future:
        fail("GROUP_SCOPE","整组退出必须覆盖当前交易组及批准的加仓目标")
    if step.condition.source=="mt4_r_v1" and anchors[alias].get("risk_basis")=="unknown":
        fail("ORIGINAL_R_UNKNOWN","触发持仓没有原始风险基准")
    details = []
    for key in step.targets:
        item = dict(alias=key)
        if key in orders:
            item.update(ticket=orders[key]["ticket"],lots=orders[key]["lots"])
            if step.intent.original_fraction:
                item["lots"]=str(fractional_lots(Decimal(anchors[key]["lots"]),Decimal(item["lots"]),step.intent,rule))
        else:
            item.update(future=True)
        details.append(item)
    if db.scalar(select(m.RuleRun.id).where(m.RuleRun.account_id==acct.id,
            m.RuleRun.rule_id==step.rule_id,m.RuleRun.target_id.in_(targets))):
        fail("RULE_CONSUMED","该组退出规则已经执行，请核对逐笔记录")
    quote = acct.snapshot["quotes"].get(step.intent.symbol)
    if not quote or not 0 <= at-quote["observed_at"] <= 15000:
        fail("QUOTE_STALE","等待新报价")
    hit = level_observation(anchors[alias],quote,step.condition)
    return dict(step_id=step.id, rule_id=step.rule_id, module=step.module, alias=alias, group_id=group,
        state="immediate" if hit else "waiting", **level_details(anchors[alias],step),
        targets=details,original_fraction=step.intent.original_fraction)


def consume(db,acct,plan,step,reason):
    key = (plan.id,plan.approved_version,step.id)
    row = db.get(m.ConditionState,key)
    if row and row.evidence.get("consumed"):
        return
    if not row:
        row = m.ConditionState(plan_id=plan.id,version=plan.approved_version,step_id=step.id)
        db.add(row)
    row.evidence = {"consumed":True,"reason":reason,"observed_at":now_ms()}
    if step.module=="add":
        trigger = db.get(m.ConditionState,(plan.id,plan.approved_version,step.trigger))
        pid = trigger.evidence.get("position_id") if trigger else None
        grant = owner(db,acct,pid) if pid else None
        if grant and grant.plan_id==plan.id and grant.version==plan.approved_version:
            group_id = db.get(m.Position,pid).group_id
            if not db.scalar(select(m.RuleRun.id).where(m.RuleRun.account_id==acct.id,
                    m.RuleRun.rule_id==step.rule_id,m.RuleRun.target_id==group_id)):
                db.add(m.RuleRun(account_id=acct.id, plan_id=plan.id, version=plan.approved_version,
                    original_version=plan.approved_version, generation=grant.generation, rule_id=step.rule_id,
                    position_id=pid, target_id=group_id, evidence=row.evidence))
    event(db,acct,"rule_skipped",{"step_id":step.id,"reason":reason},plan_id=plan.id)


def prioritize(db,acct,plan,ready):
    reducing = {key for s,_ in ready if s.module=="exit" for key in (s.targets or [s.intent.position_step])}
    flat = {key for s,_ in ready if s.intent.close_remaining for key in (s.targets or [s.intent.position_step])}
    selected = []
    for step,current in ready:
        target = step.intent.position_step
        if step.module=="add" and step.trigger in reducing:
            consume(db,acct,plan,step,"REDUCTION_PRIORITY")
        elif target in flat and not step.intent.close_remaining and not step.targets:
            consume(db,acct,plan,step,"CLOSE_PRIORITY")
        else:
            tier = (-1 if step.targets else 0) if step.intent.close_remaining else {"protection":1,"exit":2,"add":3}.get(step.module,4)
            tightness = Decimal(0)
            if step.module=="protection":
                binding = db.get(m.ConditionState,(plan.id,plan.approved_version,target))
                anchor = binding.evidence["anchor"]
                tightness = Decimal(step.intent.sl or anchor["open_price"]) * (-1 if anchor["order_type"]=="buy" else 1)
            binding = db.get(m.ConditionState,(plan.id,plan.approved_version,step.trigger or target)) if target or step.trigger else None
            position = binding.evidence.get("position_id","") if binding else ""
            selected.append(((tier,tightness,step.priority,position,step.id), step,current))
    return [(s,c) for _,s,c in sorted(selected,key=lambda x:x[0])]


def freeze(db,acct,plan,spec,step):
    from .handoff import verified_order

    def binding(alias):
        return db.get(m.ConditionState,(plan.id,plan.approved_version,alias))
    anchor = binding(step.trigger)
    if not anchor or not anchor.evidence.get("position_id") or anchor.evidence.get("transferred_to"):
        return None
    pos = db.get(m.Position,anchor.evidence["position_id"])
    if pos.status=="closed":
        return None
    quote = acct.snapshot["quotes"].get(step.intent.symbol)
    if not quote or not 0 <= now_ms()-quote["observed_at"] <= 15000:
        return None
    observation = level_observation(pos.anchor,quote,step.condition)
    if not observation:
        return None
    verified_order(db,acct,pos)
    members = []
    for alias in step.targets:
        state = binding(alias)
        if not state or not state.evidence.get("position_id"):
            if alias in spec.positions:
                fail("MANAGEMENT_CONFLICT","组内缺少已批准的持仓")
            continue
        member = db.get(m.Position,state.evidence["position_id"])
        if member.status=="closed":
            continue
        grant = owner(db,acct,member.id)
        if (not grant or grant.plan_id!=plan.id or grant.version!=plan.approved_version or
                member.group_id!=pos.group_id):
            fail("MANAGEMENT_CONFLICT","持仓组管理权已变化")
        verified_order(db,acct,member)
        quantity=Decimal(member.remaining_lots)
        if step.intent.original_fraction:
            quantity=fractional_lots(Decimal(member.anchor["lots"]),quantity,step.intent,contract(acct,step.intent))
        members.append(dict(close_lots=str(quantity),alias=alias,position_id=member.id,ticket=member.ticket,
                            lots=member.remaining_lots,generation=grant.generation))
    members.sort(key=lambda item:item["position_id"])
    for other in spec.steps:
        if other.id == step.id:
            continue
        if step.intent.close_remaining and (other.trigger or other.intent.position_step) in step.targets:
            consume(db,acct,plan,other,"GROUP_EXIT_PRIORITY")
    row = m.ConditionState(plan_id=plan.id,version=plan.approved_version,step_id=step.id,
        evidence=dict(trigger=observation,targets=members,exit_triggered=True))
    db.add(row)
    event(db,acct,"group_exit_started",{"step_id":step.id,**row.evidence},plan_id=plan.id)
    db.flush()
    return row


def advance(db,acct,plan,spec,step,row):
    from .commands import register
    from .management import resolve_position

    items = [dict(item) for item in row.evidence["targets"]]
    for item in items:
        pid = item["position_id"]
        key = digest([plan.id,plan.approved_version,step.rule_id,pid])
        child = "flat_"+key[:32]
        cmd = db.scalar(select(m.Command).where(m.Command.plan_id==plan.id,
            m.Command.version==plan.approved_version,m.Command.step_id==child))
        pos = db.get(m.Position,pid)
        if cmd:
            item.update(command_id=cmd.id,state=cmd.state)
            expected=Decimal(item["lots"])-Decimal(item.get("close_lots",item["lots"]))
            if (cmd.state=="succeeded" and Decimal(cmd.payload["lots"])==Decimal(item.get("close_lots",item["lots"]))
                    and ((not expected and pos.status=="closed") or
                         (expected and (cmd.result or {}).get("remaining_order")
                          and Decimal(cmd.result["remaining_order"]["lots"])==expected
                          and cmd.result["remaining_ticket"]==pos.ticket and Decimal(pos.remaining_lots)==expected))):
                item["confirmed"]=True
                continue
            row.evidence = {**row.evidence,"targets":items}
            fail("GROUP_EXIT_INCOMPLETE","请核对分笔回执后再处理余仓")
        if pos.status=="closed":
            item["state"]="closed"
            continue
        grant = owner(db,acct,pid)
        if (not grant or grant.plan_id!=plan.id or grant.version!=plan.approved_version or
                grant.generation!=item["generation"] or pos.ticket!=item["ticket"] or
                Decimal(pos.remaining_lots)!=Decimal(item["lots"])):
            fail("MANAGEMENT_CONFLICT","逐笔退出范围已变化")
        intent = step.intent.model_copy(update={"position_step":item["alias"]})
        payload = resolve_position(db,acct,plan.id,plan.approved_version,intent)
        if Decimal(payload["lots"])!=Decimal(item.get("close_lots",item["lots"])):
            fail("POSITION_CHANGED","实际减仓量与触发时不符")
        cmd = register(db,acct,plan,spec,step.model_copy(update={"intent":intent}),payload,at=now_ms(),
            request_id="batch:"+key,command_step=child,intent_hash=key,deadline=spec.expires_at,
            evidence={"parent_step":step.id,"position_id":pid,"trigger_evidence":row.evidence["trigger"]})
        item.update(command_id=cmd.id,state=cmd.state)
        row.evidence={**row.evidence,"targets":items}
        return True
    row.evidence={**row.evidence,"targets":items,"consumed":True,"confirmed":True,"exit_triggered":False}
    return False


def process(db,acct,plan,spec, *, selected=None):
    def priority(step):
        state=db.get(m.ConditionState,(plan.id,plan.approved_version,step.id))
        return (not (state and state.evidence.get("exit_triggered")),not step.intent.close_remaining,step.priority,step.id)

    for step in sorted((s for s in spec.steps if s.targets),key=priority):
        row = db.get(m.ConditionState,(plan.id,plan.approved_version,step.id))
        if row and row.evidence.get("consumed"):
            continue
        if step != selected and not (row and row.evidence.get("exit_triggered")):
            continue
        try:
            row = row or freeze(db,acct,plan,spec,step)
            if row and advance(db,acct,plan,spec,step,row):
                return True
        except CapabilityError as error:
            if error.code not in {"QUOTE_STALE","SPREAD_LIMIT","DEPENDENCY_PENDING"}:
                plan.state="stopped"
                event(db,acct,"management_blocked",{"step_id":step.id,"reason":error.code},plan_id=plan.id)
            return True
    return False
