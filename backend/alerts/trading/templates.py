"""Immutable recipes. Only relative rule values and symbolic references survive."""
from itertools import chain

from sqlalchemy import func, select

from ..storage import uid
from . import models as m
from .domain import fail
from .schemas import PlanSpec


def module_of(step):
    return step.module or {"open":"entry","cancel":"entry","modify":"protection","close":"exit"}[step.intent.action]


def entry_shape(condition):
    if condition.signal:
        if condition.signal.trend_pending_v1:
            shape = condition.signal.model_dump(include={
                "basis", "direction", "timeframe", "multiplier", "offset_atr_period"
            }, exclude_none=True)
            shape["trend_pending_v1"] = {"missed": "wait"}
            return shape
        return condition.signal.model_dump(include={
            "basis", "direction", "timeframe", "multiplier", "offset_atr_period", "max_chase_atr", "window_minutes"
        }, exclude_none=True)
    if condition.capture:
        return condition.capture.model_dump(include={"trigger", "timeframe", "protect_fill", "max_chase_atr", "entry_offset_v1"})
    return None


def protection_shape(condition):
    trigger = condition.managed_exit
    if not trigger or not (trigger.boundary or trigger.protection):
        return None
    shape = trigger.model_dump(include={"boundary","protection"}, exclude_none=True)
    if trigger.candle:
        shape["timeframe"] = trigger.candle.timeframe
    if trigger.boundary:
        shape["boundary"].pop("price",None)
        if trigger.boundary.stop == "fixed":
            shape["boundary"].pop("target",None)
    return shape


def exit_shape(step):
    if not step.exit_window_seconds:
        return None
    trigger = step.condition.managed_exit
    shape = {"seconds":step.exit_window_seconds}
    if trigger:
        shape.update(trigger.model_dump(include={"after_bars","below_r","drawdown_r"}, exclude_none=True))
        if trigger.candle:
            shape["timeframe"] = trigger.candle.timeframe
    if step.exit_offset:
        shape["offset"] = step.exit_offset.model_dump(include={"multiplier","timeframe"})
    if step.exit_scope:
        shape["scope"] = step.exit_scope
    return shape


def recipe(spec, modules):
    def category(step):
        return "protection" if step.defensive else module_of(step)

    chosen = [s for s in spec.steps if not modules or category(s) in modules]
    if not chosen or set(modules) - {category(s) for s in chosen}:
        fail("EMPTY_TEMPLATE","请选择计划中已有的模块")
    if (spec.split_entry and any(step.module == "entry" for step in chosen)) or any(
           step.intent.entry_policy == "candle_capture_v1" or (step.condition.managed_exit and not protection_shape(step.condition) and not exit_shape(step))
           or (step.exit_scope and not exit_shape(step) and (not step.portions or len(step.targets)>1)) or step.retain_broker_tp
           or (step.intent.action == "modify" and step.intent.tp is not None) for step in chosen):
        fail("UNSUPPORTED_TEMPLATE_RULE", "含绑定行情、券商止盈或指定持仓范围的规则，请在计划中配置")
    aliases = {s.id:"rule"+str(i+1) for i,s in enumerate(chosen)}
    slots = {}
    fields = {"symbol","rule_version","risk_limits","expires_at"}

    def ref(key):
        if key in aliases:
            return aliases[key]
        return slots.setdefault(key,"holding"+str(len(slots)+1))

    rules = []
    for step in chosen:
        intent, condition = step.intent, step.condition
        action = intent.model_dump(mode="json",exclude_none=True,include={
            "action","order_type","original_fraction","close_remaining","small_share_policy",
            "sl_policy","sizing","entry_policy"})
        if intent.position_step or intent.ticket:
            action["position_step"] = ref(intent.position_step or intent.ticket)
        for field in ("price","sl","tp","lots"):
            if getattr(intent,field) is not None:
                fields.add(field)
        signal = {"kind":condition.kind,"source":condition.source}
        if condition.scale:
            signal["scale"]=condition.scale.model_dump(exclude_none=True,exclude={"fixed_sl","stop_at","protect","flatten","ladder","total_lots","spacing"})
            fields.update({"market_revision","total_lots","ladder","spacing","stop_at","coverage"})
        if shape := exit_shape(step):
            signal["exit_shape"] = shape
            if condition.kind == "at_time":
                fields.add("execute_at")
            if step.target_lots:
                fields.add("lots")
            if condition.managed_exit and condition.managed_exit.points:
                fields.add("points")
            if condition.market or (condition.managed_exit and condition.managed_exit.candle):
                fields.add("market_revision")
        if protection := protection_shape(condition):
            signal["protection_shape"] = protection
            fields.add("market_revision")
            if condition.managed_exit.points:
                fields.add("points")
        if condition.kind=="drawdown_r" or condition.source=="mt4_r_v1" or (protection and protection.get("protection",{}).get("start")=="r"):
            signal["threshold"] = condition.threshold
        elif condition.threshold is not None:
            fields.add("threshold")
        if shape := entry_shape(condition):
            signal["entry_shape"] = shape
            fields.update({"market_revision", "entry_deadline"})
            if shape.get("basis") == "trend":
                fields.add("points")
        if condition.dynamic:
            fields.update({"dynamic","market_revision"})
        if condition.drawing:
            fields.add("drawing")
        rule = dict(id=aliases[step.id],module=module_of(step),intent=action,condition=signal,
                    requires_break_even=step.requires_break_even,priority=step.priority)
        if step.initial_stop_v1:
            rule["initial_stop_v1"] = step.initial_stop_v1.model_dump(exclude_none=True)
            fields.add("market_revision")
        if step.capture_fixed_sl:
            rule["capture_fixed"] = True
            fields.add("sl")
        if step.portions:
            rule["portions"] = step.portions
        if step.defensive:
            rule["defensive"] = True
        if step.trigger:
            rule["trigger"] = ref(step.trigger)
        if step.targets:
            rule["targets"] = [ref(k) for k in step.targets]
        if step.after:
            if step.after in aliases:
                rule["after"] = ref(step.after)
            else:
                fields.add("dependency")
                rule["dependency"] = ref(step.after)
        if step.module=="add":
            fields.update({"group_budget_usd","max_adds","add_deadline"})
        rules.append(rule)
    return dict(steps=rules,slots=list(slots.values()),required=sorted(fields),
                **({"management_end":"until_flat"} if spec.management_end=="until_flat" else {}))


def latest(db,acct,template_id):
    return db.scalar(select(m.TemplateRevision).where(m.TemplateRevision.account_id==acct.id,
        m.TemplateRevision.template_id==template_id).order_by(m.TemplateRevision.version.desc()).limit(1))


def view(row):
    return {k:getattr(row,k) for k in ("template_id","version","body","author","name","archived","created_at")}


def list_templates(db,acct,q):
    table=m.TemplateRevision
    stmt=select(table).where(table.account_id==acct.id)
    if q.template_id:
        stmt=stmt.where(table.template_id==q.template_id)
    if q.version:
        if not q.template_id:
            fail("INVALID_ARGUMENT","请同时指定模板和版本")
        stmt=stmt.where(table.version==q.version)
    else:
        newest=select(table.template_id,func.max(table.version).label("v")).where(
            table.account_id==acct.id).group_by(table.template_id).subquery()
        stmt=stmt.join(newest,(newest.c.template_id==table.template_id)&(newest.c.v==table.version)).where(
            table.archived.is_(False))
    rows=list(db.scalars(stmt.order_by(table.created_at.desc(),table.template_id).offset(q.cursor).limit(q.limit+1)))
    return dict(items=[view(r) for r in rows[:q.limit]],next_cursor=q.cursor+q.limit if len(rows)>q.limit else None)


def save_template(db,acct,q,author):
    from .service import idempotent

    def append_template(db,acct,q):
        old=latest(db,acct,q.template_id) if q.template_id else None
        if q.template_id and (not old or old.version!=q.expected_version or old.archived):
            fail("VERSION_CONFLICT","模板版本已变化或已归档")
        if q.archive:
            body,name=old.body,old.name
        else:
            source=db.get(m.Revision,(q.source_plan_id,q.source_version))
            if not source or source.account_id!=acct.id:
                fail("NOT_FOUND","未找到本账户的计划版本")
            body=recipe(PlanSpec.model_validate(source.spec),q.modules)
            name=q.name.strip()
        row=m.TemplateRevision(account_id=acct.id,template_id=q.template_id or uid(),version=q.expected_version+1,
            name=name,author=author,body=body,archived=q.archive)
        db.add(row)
        db.flush()
        return view(row)

    return idempotent(db,acct,q,append_template)


def verify_source(db,acct,q):
    spec=q.spec
    ref=spec.template_source
    if q.plan_id:
        previous=db.get(m.Revision,(q.plan_id,q.expected_version))
        if (previous and previous.account_id==acct.id and
                previous.spec.get("template_source")==ref.model_dump(exclude_unset=True)):
            return
    row=latest(db,acct,ref.template_id)
    if not row or row.archived or row.version!=ref.version:
        fail("TEMPLATE_CHANGED","模板已更改或归档，请重新选择")
    by_id={s.id:s for s in spec.steps}
    groups=ref.instances or [list(by_id)]
    ids=list(chain.from_iterable(groups))
    if len(set(ids))!=len(ids) or not set(ids)<=by_id.keys():
        fail("TEMPLATE_INCOMPLETE","模板引用了重复或缺失的规则")
    for group in groups:
        verify_instance(row.body,[by_id[k] for k in group])


def verify_instance(body,steps):
    rules=body["steps"]
    if len(steps)!=len(rules):
        fail("TEMPLATE_INCOMPLETE","请补齐模板的管理动作")
    if any(s.rule_id for s in steps):
        fail("TEMPLATE_IDENTITY","套用模板时不能携带已有规则编号")
    bindings={r["id"]:s.id for r,s in zip(rules,steps,strict=True)}

    def bind(slot,actual):
        if slot is None and actual is None:
            return
        if not slot or not actual or bindings.setdefault(slot,actual)!=actual:
            fail("TEMPLATE_DEPENDENCY","请核对目标持仓和前置规则")

    for rule,step in zip(rules,steps,strict=True):
        intent=rule["intent"]
        signal=rule["condition"]
        if (step.portions != rule.get("portions") or step.defensive != rule.get("defensive")
                or protection_shape(step.condition) != signal.get("protection_shape")):
            fail("TEMPLATE_INCOMPLETE","保护条件或分批份数与模板不一致")
        if step.condition.scale and step.condition.scale.model_dump(exclude_none=True,
                exclude={"fixed_sl","stop_at","protect","flatten","ladder","total_lots","spacing"})!=signal.get("scale"):
            fail("TEMPLATE_INCOMPLETE","加仓公式与模板不一致")
        if exit_shape(step) != signal.get("exit_shape"):
            fail("TEMPLATE_INCOMPLETE","平仓窗口、范围或参数与模板不一致")
        if ((step.initial_stop_v1.model_dump(exclude_none=True) if step.initial_stop_v1 else None)
                != rule.get("initial_stop_v1") or bool(step.capture_fixed_sl) != bool(rule.get("capture_fixed"))):
            fail("TEMPLATE_INCOMPLETE","初始止损与模板不一致")
        if entry_shape(step.condition) != signal.get("entry_shape"):
            fail("TEMPLATE_INCOMPLETE", "入场信号与模板不一致，请重新绑定")
        same_order_type=step.intent.order_type==intent.get("order_type")
        if (rule["module"]=="entry" and intent["action"]=="open" and signal["kind"]=="immediate"):
            # A plan entry template records direction/order shape, while the new
            # pending-entry plan derives limit vs stop from its current target.
            expected=(intent.get("order_type") or "")
            actual=(step.intent.order_type or "")
            expected_side="buy" if expected.startswith("buy") else "sell" if expected.startswith("sell") else ""
            actual_side="buy" if actual.startswith("buy") else "sell" if actual.startswith("sell") else ""
            same_order_type=bool(expected_side) and expected_side==actual_side
        if (module_of(step)!=rule["module"] or step.intent.action!=intent["action"]
                or step.condition.kind!=signal["kind"] or step.condition.source!=signal["source"]
                or step.intent.sl_policy!=intent.get("sl_policy")
                or not same_order_type
                or step.intent.sizing!=intent.get("sizing")
                or step.intent.entry_policy!=intent.get("entry_policy")
                or step.intent.small_share_policy!=intent.get("small_share_policy")
                or step.requires_break_even!=rule.get("requires_break_even")
                or step.priority!=rule.get("priority")
                or bool(step.intent.close_remaining)!=bool(intent.get("close_remaining"))
                or bool(step.intent.original_fraction)!=bool(intent.get("original_fraction"))
                or len(step.targets)!=len(rule.get("targets",[]))):
            fail("TEMPLATE_INCOMPLETE","动作或触发类型不一致，请重新选择模板")
        bind(intent.get("position_step"),step.intent.position_step or step.intent.ticket)
        bind(rule.get("trigger"),step.trigger)
        for slot,target in zip(rule.get("targets",[]),step.targets,strict=True):
            bind(slot,target)
        if "dependency" in rule:
            # A filled holding can replace an omitted entry, never an unrelated prerequisite.
            actual=step.after
            if not actual and rule["dependency"]==intent.get("position_step"):
                actual=step.intent.position_step
            bind(rule["dependency"],actual)
        else:
            bind(rule.get("after"),step.after)
    if len(set(bindings.values()))!=len(bindings):
        fail("TEMPLATE_DEPENDENCY","不同占位符不能绑定同一目标")
