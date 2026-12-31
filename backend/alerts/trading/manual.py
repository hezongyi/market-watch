"""One-off ticket actions are approved against the current management generation."""
from sqlalchemy import select

from . import models as m
from .domain import digest, fail, order_hash
from .schemas import PlanSpec


def impact(db,acct,step):
    from .handoff import verified_order

    intent=step.intent
    if not intent.ticket or intent.action not in {"modify","close"}:
        return None
    rows=db.execute(select(m.Position,m.Assignment).join(m.Assignment,
        (m.Assignment.position_id==m.Position.id)&(m.Assignment.account_id==m.Position.account_id)).where(
        m.Position.account_id==acct.id,m.Position.status!="closed",m.Position.ticket==intent.ticket,
        m.Assignment.ended_at.is_(None))).all()
    if not rows:
        from .positions import active_legacy_tickets
        if intent.ticket in active_legacy_tickets(db, acct):
            fail("MANAGEMENT_CONFLICT","旧计划仍在值守，请先停止原计划或升级管理规则，再审阅手工操作")
        return None
    if len(rows)!=1 or acct.snapshot.get("reconcile_next_snapshot"):
        fail("RECONCILIATION_REQUIRED","请等待持仓核对完成")
    pos,grant=rows[0]
    live=verified_order(db,acct,pos)
    manager=db.get(m.Plan,grant.plan_id)
    if grant.version!=manager.approved_version:
        fail("MANAGEMENT_CONFLICT","管理版本待核对")
    spec=PlanSpec.model_validate(db.get(m.Revision,(manager.id,grant.version)).spec)
    facts={c.step_id:c.evidence for c in db.scalars(select(m.ConditionState).where(
        m.ConditionState.plan_id==manager.id,m.ConditionState.version==grant.version))}
    aliases={k for k,v in facts.items() if v.get("position_id")==pos.id}
    if spec.attached:
        aliases.add("holding")
    origin=db.get(m.Command,pos.origin_key)
    if origin and origin.plan_id==manager.id:
        aliases.add(origin.step_id)
    completed=set(db.scalars(select(m.Command.step_id).where(m.Command.plan_id==manager.id,
        m.Command.version==grant.version,m.Command.state=="succeeded")))
    skipped=[]
    for rule in spec.steps:
        state=facts.get(rule.id,{})
        if state.get("consumed") or rule.id in completed:
            continue
        if not aliases.intersection([rule.trigger,rule.intent.position_step,*rule.targets]):
            continue
        if state.get("exit_triggered"):
            from .triggers import trigger_blocks
            if trigger_blocks(db, manager.id, grant.version, rule, state):
                fail("RECONCILIATION_REQUIRED","已触发退出，请先核对逐笔结果")
        if intent.action=="close" and (rule.intent.action=="close" or rule.module=="add"):
            skipped.append(dict(step_id=rule.id,module=rule.module or "exit"))
    return dict(step_id=step.id,position_id=pos.id,ticket=pos.ticket,order_hash=order_hash(live),
        manager_plan_id=manager.id,manager_title=spec.title,version=grant.version,generation=grant.generation,
        skipped=skipped,action=intent.action)


def check_approval(db,acct,plan,step):
    if not step.intent.ticket:
        return
    current=impact(db,acct,step)
    key=f"manual:{plan.id}:{plan.approved_version}:{step.id}"
    event=db.scalar(select(m.Event).where(m.Event.account_id==acct.id,m.Event.source_key==key))
    if current!=(event.payload if event else None):
        fail("MANAGEMENT_CONFLICT","托管范围已变化，请重新审阅单次操作")


def approve(db,acct,row,check,q):
    from .service import event

    impacts=check.get("manual_impacts",[])
    expected=digest([row.id,row.version,q.digest,impacts]) if impacts else None
    if expected!=q.impact_digest:
        fail("REVIEW_CHANGED","请在新版手机端审阅单次操作对托管规则的影响")
    for item in impacts:
        event(db,acct,"manual_reviewed",item,plan_id=row.id,
              key=f"manual:{row.id}:{row.version}:{item['step_id']}")


def record(db,acct,cmd):
    from .positions import link
    from .service import event

    if cmd.payload["action"] not in {"modify","close"}:
        return
    prior=db.scalar(select(m.Event).where(m.Event.account_id==acct.id,
        m.Event.source_key==f"manual:{cmd.plan_id}:{cmd.version}:{cmd.step_id}"))
    if not prior:
        return
    item=prior.payload
    pos=db.get(m.Position,item["position_id"])
    if item["action"]=="modify":
        link(db,cmd,pos,cmd.result["order"])
    pid=item["manager_plan_id"]
    for rule in item["skipped"]:
        if rule["module"]=="add":
            from .group_exit import consume
            spec=PlanSpec.model_validate(db.get(m.Revision,(pid,item["version"])).spec)
            step=next(s for s in spec.steps if s.id==rule["step_id"])
            consume(db,acct,db.get(m.Plan,pid),step,"MANUAL_REDUCTION")
            db.flush()
        key=(pid,item["version"],rule["step_id"])
        state=db.get(m.ConditionState,key)
        if not state:
            state=m.ConditionState(plan_id=pid,version=item["version"],step_id=rule["step_id"])
            db.add(state)
        state.evidence={**(state.evidence or {}),"consumed":True,"reason":"MANUAL_REDUCTION",
                        "command_id":cmd.id,"confirmed":False,"exit_triggered":False}
    event(db,acct,"manual_confirmed",dict(item,remaining_ticket=pos.ticket,remaining_lots=pos.remaining_lots),
          command_id=cmd.id,plan_id=pid,key="manual-result:"+cmd.id)


def settle_closes(db, acct, plans):
    """A one-off close can run directly from approved without activation."""
    from decimal import Decimal

    from .reconciliation import matches
    from .service import event

    candidates = {p.id: p for p in plans if p.state == "approved" and p.version == p.approved_version}
    snap = acct.snapshot
    if not candidates or snap.get("reconcile_next_snapshot"):
        return
    live = {o["ticket"] for o in snap["orders"]}
    history = {}
    for order in snap["history"]:
        if order["status"] == "closed":
            history.setdefault(order["ticket"], []).append(order)
    commands = {}
    for cmd in db.scalars(select(m.Command).where(
            m.Command.account_id == acct.id, m.Command.plan_id.in_(candidates))):
        commands.setdefault(cmd.plan_id, []).append(cmd)
    for pid, rows in commands.items():
        if len(rows) != 1:
            continue
        cmd = rows[0]
        plan = candidates[pid]
        payload, result = cmd.payload, cmd.result or {}
        ticket = payload.get("ticket")
        fact = result.get("order") or {}
        if (cmd.version != plan.version or cmd.state != "succeeded" or payload.get("action") != "close"
                or not ticket or ticket in live or result.get("broker_verified") is not True
                or result.get("remaining_ticket") or result.get("remaining_order")
                or fact.get("status") != "closed" or fact.get("ticket") != ticket
                or fact.get("symbol") != payload.get("symbol") or not payload.get("lots")
                or order_hash(dict(fact, status="position")) != payload.get("expected_order_hash")
                or Decimal(fact["lots"]) != Decimal(payload["lots"])):
            continue
        spec = db.get(m.Revision, (pid, plan.version)).spec
        steps = spec["steps"]
        if (len(steps) != 1 or steps[0]["id"] != cmd.step_id
                or steps[0]["intent"].get("ticket") != ticket
                or steps[0]["intent"]["action"] != "close"
                or any(spec.get(k) for k in ("positions", "attached", "external", "management_rules"))):
            continue
        if not any(matches(fact, h) and h["broker_time"] == fact["broker_time"]
                   and Decimal(h["lots"]) == Decimal(fact["lots"]) for h in history.get(ticket, [])):
            continue
        plan.state = "completed"
        event(db, acct, "plan_completed", {"reason": "manual_close", "ticket": ticket},
              plan_id=pid, command_id=cmd.id, key="manual-close:" + cmd.id)
