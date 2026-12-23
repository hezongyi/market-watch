"""A fresh, mobile-only approval for one proven unfilled portion target."""
from decimal import Decimal

from sqlalchemy import select

from ..storage import now_ms
from . import commands, group_exit, management, portions, service
from . import models as m
from .domain import check_intent, digest, fail
from .revisions import owner
from .schemas import PlanSpec


def review(db, acct, q, *, approve=False):
    service.ensure_mutable(db, acct)
    plan = service.plan(db, acct, q.plan_id, lock=True)
    at = now_ms()
    if (plan.version != q.version or plan.approved_version != q.version
            or plan.state not in {"active", "paused_entries"} or commands.blocking(db, acct.id)):
        fail("VERSION_CONFLICT", "计划已变化或仍有指令待核对")
    rev = db.get(m.Revision, (plan.id, q.version))
    spec = PlanSpec.model_validate(rev.spec)
    step = next((s for s in spec.steps if s.id == q.step_id and s.portions), None)
    row = db.get(m.ConditionState, (plan.id, q.version, q.step_id))
    fact = row.evidence if row else {}
    if (not step or not fact.get("portion_blocked") or fact.get("consumed")
            or not fact.get("targets") or not portions.settled(db, row)):
        fail("PORTION_CONFLICT", "当前分批不可补执行")
    part = fact["portion"]
    pending = [t for t in fact["targets"] if not t.get("confirmed")]
    if len(pending) != 1 or pending[0].get("command_id","unsent") != q.command_id:
        fail("PORTION_CONFLICT", "请先核对其他目标")
    item = pending[0]
    unsent = q.command_id=="unsent" and item.get("state")=="unsent" and fact.get("window_missed")
    prev = None if unsent else db.get(m.Command, q.command_id)
    if not unsent and (not prev or prev.account_id != acct.id or prev.state not in {"expired", "rejected"}
            or (prev.state == "expired" and prev.generation is not None)):
        fail("PORTION_CONFLICT", "上一笔结果尚不明确")
    if approve:
        portions.collect(db, acct, plan, spec, at)
    for other in spec.steps:
        if not other.intent.close_remaining:
            continue
        state = db.get(m.ConditionState, (plan.id, q.version, other.id))
        if state and any(state.evidence.get(k) for k in ("exit_signal","flat_signal","exit_triggered")):
            fail("PORTION_CONFLICT", "全平已触发，请重新核对")
    for target in fact["targets"]:
        pid = target["position_id"]
        pos = db.get(m.Position, pid)
        grant = owner(db, acct, pid)
        expected = Decimal(target["lots"]) - (Decimal(target["close_lots"]) if target.get("confirmed") else 0)
        if (not expected and target.get("confirmed") and pos.status=="closed" and not Decimal(pos.remaining_lots)):
            continue
        if (not grant or grant.plan_id != plan.id or grant.version != q.version
                or grant.generation != target["generation"] or pos.status != "open"
                or Decimal(pos.remaining_lots) != expected):
            fail("MANAGEMENT_CONFLICT", "管理权或余仓已变化")
        from .handoff import verified_order
        verified_order(db, acct, pos)
    intent = step.intent.model_copy(update={"position_step":item["alias"], "lots":item["close_lots"]})
    payload = management.resolve_position(db, acct, plan.id, q.version, intent)
    if payload["ticket"] != item["ticket"] or Decimal(payload["lots"]) != Decimal(item["close_lots"]):
        fail("POSITION_CHANGED", "目标持仓已变化")
    check_intent(acct, payload, at, risk_limit=spec.max_account_risk_usd)
    quote = acct.snapshot["quotes"][intent.symbol]
    order = next(o for o in acct.snapshot["orders"] if o["ticket"] == payload["ticket"])
    price = quote["bid" if order["order_type"]=="buy" else "ask"]
    deadline = q.deadline if approve else min(at+30000, spec.expires_at)
    if not at < deadline <= min(at+30000, spec.expires_at):
        fail("EXIT_WINDOW_MISSED", "补执行审阅已过期")
    result = dict(plan_id=plan.id, version=q.version, step_id=step.id, command_id=q.command_id,
                  ticket=item["ticket"], lots=item["close_lots"], number=part["number"],
                  trigger=fact["trigger"], reason=((prev.result or {}).get("reason") or prev.state) if prev else "EXIT_WINDOW_MISSED",
                  deadline=deadline, price=q.price if approve else price,
                  max_spread=intent.max_spread, max_deviation=intent.max_deviation)
    token = digest([acct.id, rev.digest, result, payload, fact["targets"]])
    if not approve:
        return {**result,"digest":token}
    if q.digest != token or abs(Decimal(price)-Decimal(q.price)) > Decimal(intent.max_deviation):
        fail("VERSION_CONFLICT", "价格偏离或审阅已变化，请重新核对")
    attempts = [*item.get("prior_commands", []), prev.id] if prev else []
    targets = [{**t, "prior_commands":attempts, "retry_deadline":deadline, "review":token, "review_price":q.price}
               if t is item else t for t in fact["targets"]]
    row.evidence = {**fact, "window_missed":False, "reason":None, "targets":targets, "exit_triggered":True, "portion_blocked":False}
    for sibling in db.scalars(select(m.ConditionState).where(m.ConditionState.plan_id==plan.id,
            m.ConditionState.version==q.version)):
        other = sibling.evidence
        if (other.get("portion_blocked") and not other.get("targets")
                and (other.get("portion") or {}).get("scope")==part["scope"]
                and other["portion"]["number"] > part["number"] and other.get("blocked_by")==step.id):
            sibling.evidence = {**other, "portion_blocked":False}
    if not group_exit.advance(db, acct, plan, spec, step, row):
        fail("PORTION_CONFLICT", "没有可执行目标")
    new = next(t["command_id"] for t in row.evidence["targets"] if t.get("review")==token)
    service.event(db, acct, "portion_retry", result, plan_id=plan.id, command_id=new, key="retry:"+token)
    return {"command_id":new}


def approve_retry(db, acct, q):
    return review(db, acct, q, approve=True)
