"""Freeze a reviewed exit's participants before registering any child command."""
from decimal import Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from .domain import digest, fail
from .events import event
from .exits import fixed_lots, fractional_lots
from .managed_exit import check_existing_tp, evaluate
from .market_basis import level_quote
from .order_target import contract
from .position_watch import level_observation
from .revisions import level_details, owner


def next_exit(db, plan, spec, conditions):
    """One user-facing action per unified price rule, including the compact plan list."""
    states = {item.step_id: item.evidence for item in conditions}
    for step in spec["steps"]:
        intent = step["intent"]
        signal = step.get("condition") or {}
        target = states.get(step["id"], {})
        if (not step.get("exit_scope") or not intent.get("close_remaining")
                or signal.get("source") != "mt4_exit_v1" or target.get("consumed")):
            continue
        if target.get("exit_triggered"):
            targets = target["targets"]
            count = sum(bool(item.get("confirmed")) for item in targets)
            pending = sum(Decimal(item["close_lots"]) for item in targets if not item.get("confirmed"))
            return f"整组平仓 · 已确认 {count}/{len(targets)} 笔" + (
                f" · 另 {pending.normalize():f} 手待核对" if pending else "")
        members = [states.get(alias, {}) for alias in step["targets"]]
        if any(item.get("transferred_to") or not item.get("position_id") for item in members):
            continue
        lots = list(db.scalars(select(m.Position.remaining_lots).join(m.Assignment,
            m.Assignment.position_id == m.Position.id).where(m.Assignment.account_id == plan.account_id,
            m.Assignment.plan_id == plan.id, m.Assignment.version == plan.approved_version,
            m.Assignment.ended_at.is_(None), m.Position.status == "open",
            m.Position.id.in_([item["position_id"] for item in members]))))
        if not lots:
            continue
        side = "Bid" if members[0]["anchor"]["order_type"] == "buy" else "Ask"
        sign = "≥" if signal["kind"] == "at_or_above" else "≤"
        return f"{side} {sign} {signal['threshold']} 时平清 {len(lots)} 笔，共 {sum(map(Decimal, lots)):f} 手"
    return None


def tp_clearances(spec, step):
    if not step.exit_scope or step.retain_broker_tp or step.condition.source != "mt4_exit_v1":
        return {}
    clearances = {}
    for earlier in spec.steps:
        if earlier.id == step.id:
            break
        intent = earlier.intent
        if (intent.position_step in step.targets and intent.action == "modify" and intent.tp is not None
                and Decimal(intent.tp) == 0):
            clearances[intent.position_step] = earlier.id
    return clearances


def awaiting_tp_clearance(db, acct, plan, spec, step):
    for alias, clearance in tp_clearances(spec, step).items():
        binding = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
        if binding and binding.evidence.get("position_id"):
            position = db.get(m.Position, binding.evidence["position_id"])
            if position and position.status == "closed":
                continue
        fact = db.get(m.ConditionState, (plan.id, plan.approved_version, clearance))
        command = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
            m.Command.version == plan.approved_version, m.Command.step_id == clearance))
        if command and command.state in {"rejected", "expired"}:
            fail("BROKER_TP_CLEAR_FAILED", "券商止盈清除未完成，请核对后重新审阅")
        if acct.snapshot.get("reconcile_next_snapshot") or not (
                (command and command.state == "succeeded") or (fact and fact.evidence.get("confirmed"))):
            return True
    return False


def preview(db, acct, spec, step, anchors, orders, at, *, reset_scope=False):
    alias = step.trigger
    if (step.module != "exit" or not (step.portions or step.intent.close_remaining or step.intent.original_fraction or step.target_lots) or not step.targets or
            len(set(step.targets)) != len(step.targets) or alias not in anchors
            or step.intent.position_step != alias or alias not in step.targets
            or (step.condition.kind not in {"at_or_above","at_or_below"} and not step.condition.managed_exit) or step.after):
        fail("GROUP_SCOPE", "整组退出须明确列出触发仓及每笔退出目标")
    reference = db.get(m.Position, spec.positions[alias]) if alias in spec.positions else None
    if anchors[alias]["symbol"] != step.intent.symbol:
        fail("INCOMPATIBLE_POSITION", "退出合约不匹配")
    rule = contract(acct,step.intent)
    targets = {spec.positions[k] for k in step.targets if k in spec.positions}
    if step.exit_scope:
        future = {s.id for s in spec.steps if s.module == "add" and s.trigger in step.targets}
        if not set(step.targets) <= orders.keys() | future:
            fail("GROUP_SCOPE", "整组退出须选择计划内已审阅的持仓或获批加仓")
    else:
        if reference is None:
            fail("GROUP_SCOPE", "整组退出需要已有交易组")
        existing = {p.id for p in db.scalars(select(m.Position).where(m.Position.account_id==acct.id,
            m.Position.group_id==reference.group_id,m.Position.status!="closed"))}
        future = {s.id for s in spec.steps if s.module=="add" and s.trigger in spec.positions and
                  db.get(m.Position,spec.positions[s.trigger]).group_id==reference.group_id}
        if targets != existing or set(step.targets) - spec.positions.keys() != future:
            fail("GROUP_SCOPE", "整组退出必须覆盖当前交易组及批准的加仓目标")
    if step.condition.source=="mt4_r_v1" and anchors[alias].get("risk_basis")=="unknown":
        fail("ORIGINAL_R_UNKNOWN","触发持仓没有原始风险基准")
    details = []
    clearances = tp_clearances(spec, step)
    for key in step.targets:
        item = dict(alias=key)
        if key in orders:
            order = orders[key]
            check_existing_tp(step, order, clear_predecessor=key in clearances)
            item.update(ticket=order["ticket"], lots=order["lots"], original_lots=anchors[key]["lots"],
                        entry=anchors[key]["open_price"], current_tp=order["tp"], stop=order["sl"])
            if key in clearances and Decimal(order["tp"]) > 0:
                item["requires_broker_tp_clear"] = clearances[key]
            if step.portions:
                from .portions import preview_schedule
                schedule, reset = preview_schedule(db, acct, spec, step, key, order, rule, reset_scope=reset_scope)
                if reset:
                    item["reset"] = reset
                item["schedule"] = [str(n) for n in schedule]
                item["lots"] = item["schedule"][0]
            elif step.intent.original_fraction:
                item["lots"]=str(fractional_lots(Decimal(anchors[key]["lots"]),Decimal(item["lots"]),step.intent,rule))
            elif key in step.target_lots:
                item["lots"] = str(fixed_lots(Decimal(step.target_lots[key]), Decimal(item["lots"]), rule))
            item["remaining_lots"] = str(Decimal(order["lots"]) - Decimal(item["lots"]))
        else:
            item.update(future=True)
        details.append(item)
    if db.scalar(select(m.RuleRun.id).where(m.RuleRun.account_id==acct.id,
            m.RuleRun.rule_id==step.rule_id,m.RuleRun.target_id.in_(targets))):
        fail("RULE_CONSUMED","该组退出规则已经执行，请核对逐笔记录")
    quote = acct.snapshot["quotes"].get(step.intent.symbol)
    if not quote or not 0 <= at-quote["observed_at"] <= 15000:
        fail("QUOTE_STALE","等待新报价")
    if step.condition.managed_exit:
        hit = evaluate(db, acct, step, anchors[alias], at, orders=[orders[k] for k in step.targets if k in orders])
    else:
        hit = level_observation(anchors[alias], level_quote(db, acct, step, quote, at), step.condition)
    return dict(step_id=step.id, rule_id=step.rule_id, module=step.module, alias=alias,
        group_id=reference.group_id if reference and not step.exit_scope else None,
        state="immediate" if hit and not hit.get("consume") and not any(d.get("requires_broker_tp_clear") for d in details) else "waiting",
        **level_details(anchors[alias],step),
        targets=details,original_fraction=step.intent.original_fraction,
        **({"trigger_evidence": hit} if step.condition.managed_exit and hit and
           step.condition.kind != "net_profit" else {}))


def consume(db,acct,plan,step,reason):
    key = (plan.id,plan.approved_version,step.id)
    row = db.get(m.ConditionState,key)
    if row and row.evidence.get("consumed"):
        return
    if not row:
        row = m.ConditionState(plan_id=plan.id,version=plan.approved_version,step_id=step.id)
        db.add(row)
    row.evidence = {**(row.evidence or {}), "consumed":True,"exit_triggered":False,"reason":reason,"observed_at":now_ms()}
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
            if step.module != "protection":
                consume(db,acct,plan,step,"CLOSE_PRIORITY")
        else:
            from .coordination import candidate_tier
            tier = candidate_tier(step)
            tightness = Decimal(0)
            if step.module=="protection":
                binding = db.get(m.ConditionState,(plan.id,plan.approved_version,target))
                anchor = binding.evidence["anchor"]
                tightness = Decimal(step.intent.sl or anchor["open_price"]) * (-1 if anchor["order_type"]=="buy" else 1)
            binding = db.get(m.ConditionState,(plan.id,plan.approved_version,step.trigger or target)) if target or step.trigger else None
            position = binding.evidence.get("position_id","") if binding else ""
            selected.append(((tier,tightness,step.priority,position,step.id), step,current))
    return [(s,c) for _,s,c in sorted(selected,key=lambda x:x[0])]


def cancel_entry_on_exit(db, plan, spec, step):
    """Mark the approved generation once. The entry reconciler owns all cancellation commands."""
    if not (spec.touch and step.cancel_entry_remainder and step.intent.close_remaining):
        return
    from .workflow_actions import record

    gate = db.get(m.PlanControl, plan.id)
    if not gate or gate.facts.get("cancel_entry") != plan.approved_version:
        record(db, plan, cancel_entry=plan.approved_version)


def freeze(db,acct,plan,spec,step,observation=None):
    from .handoff import verified_order
    from .portions import distribute, touch_exit

    def binding(alias):
        return db.get(m.ConditionState,(plan.id,plan.approved_version,alias))

    aggregate = touch_exit(spec, step) and not step.intent.close_remaining
    anchor = binding(step.trigger)
    if not anchor or not anchor.evidence.get("position_id") or anchor.evidence.get("transferred_to"):
        return None
    pos = db.get(m.Position,anchor.evidence["position_id"])
    if not pos or pos.account_id != acct.id:
        fail("MANAGEMENT_CONFLICT", "触发仓已变化")
    if pos.status=="closed" and not touch_exit(spec, step) and (not step.exit_scope or step.condition.source=="mt4_r_v1"):
        return None
    portion = None
    if step.portions:
        from .portions import next_reserved
        queued = next_reserved(db, plan, spec)
        if not queued or queued[0].id != step.id:
            fail("SHARE_UNEXECUTABLE", "尚未预留本份")
        portion = binding(step.id).evidence["portion"]
        observation = portion["trigger"]
        if now_ms() >= observation["execution_deadline"]:
            fail("EXIT_WINDOW_MISSED", "本份已过执行窗口")
    elif step.intent.close_remaining and binding(step.id) and binding(step.id).evidence.get("flat_signal"):
        observation = binding(step.id).evidence["flat_signal"]
        if now_ms() >= observation["execution_deadline"]:
            fail("EXIT_WINDOW_MISSED","全平信号已超窗")
    elif not step.condition.managed_exit and not step.exit_window_seconds:
        quote = acct.snapshot["quotes"].get(step.intent.symbol)
        if not quote or not 0 <= now_ms()-quote["observed_at"] <= 15000:
            return None
        observation = level_observation(pos.anchor, level_quote(db, acct, step, quote, now_ms()), step.condition)
    if not observation:
        return None
    if step.exit_window_seconds and now_ms() >= observation["execution_deadline"]:
        fail("EXIT_WINDOW_MISSED", "整组信号已超窗")
    if pos.status != "closed":
        verified_order(db,acct,pos)
    members = []
    originals = {}
    pending_entries = []
    entry_legs = {s.id: s for s in spec.steps[:2]} if spec.split_entry else {}
    frozen = observation.get("exit_positions") if spec.touch and step.intent.close_remaining else None
    for alias in step.targets:
        state = binding(alias)
        if frozen is not None:
            if alias not in frozen:
                continue
            if not state or state.evidence.get("position_id") != frozen[alias]:
                fail("MANAGEMENT_CONFLICT", "全平信号触发时的持仓已变化")
        if not state or not state.evidence.get("position_id"):
            if aggregate or alias in spec.positions or alias in spec.external:
                fail("MANAGEMENT_CONFLICT","组内缺少已批准的持仓")
            if step.intent.close_remaining and alias in entry_legs:
                command = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
                    m.Command.version == plan.approved_version, m.Command.step_id == alias))
                if command and command.state == "succeeded" and not (state and state.evidence.get("confirmed")):
                    pending_entries.append(alias)
                elif not command or (command.state == "accepted" and command.generation is None):
                    if command:
                        command.state, command.updated_at = "expired", now_ms()
                        command.result = {"code": "GROUP_EXIT_PRIORITY"}
                    from .pending_entry import skip_split_remainder

                    skip_split_remainder(db, acct, plan, entry_legs[alias], "GROUP_EXIT_PRIORITY")
            continue
        member = db.get(m.Position,state.evidence["position_id"])
        if aggregate:
            if (not member or member.account_id != acct.id or member.group_id != pos.group_id
                    or member.id in originals or state.evidence.get("transferred_to")):
                fail("MANAGEMENT_CONFLICT", "首仓退出范围已变化")
            originals[member.id] = Decimal(member.anchor["lots"])
            if portion and (member.id not in portion["expected"] or
                    Decimal(member.remaining_lots) != Decimal(portion["expected"][member.id])):
                fail("POSITION_CHANGED", "分批余量已改变")
        if member.status=="closed":
            continue
        grant = owner(db,acct,member.id)
        if (not grant or grant.plan_id!=plan.id or grant.version!=plan.approved_version or
                member.anchor["symbol"] != pos.anchor["symbol"] or
                member.anchor["order_type"].split("_")[0] != pos.anchor["order_type"].split("_")[0] or
                (not step.exit_scope and member.group_id != pos.group_id)):
            fail("MANAGEMENT_CONFLICT","持仓组管理权已变化")
        check_existing_tp(step, verified_order(db,acct,member))
        quantity=Decimal(member.remaining_lots)
        if portion:
            if quantity != Decimal(portion["expected"][member.id]):
                fail("POSITION_CHANGED", "分批余量已改变")
            if aggregate and member.id not in portion["amounts"]:
                continue
            quantity = fixed_lots(Decimal(portion["amounts"][member.id]), quantity, contract(acct, step.intent))
        elif not aggregate and step.intent.original_fraction:
            quantity=fractional_lots(Decimal(member.anchor["lots"]),quantity,step.intent,contract(acct,step.intent))
        elif not aggregate and alias in step.target_lots:
            quantity = fixed_lots(Decimal(step.target_lots[alias]), quantity, contract(acct, step.intent))
        members.append(dict(close_lots=str(quantity),alias=alias,position_id=member.id,ticket=member.ticket,
                            lots=member.remaining_lots,generation=grant.generation,state="unsent"))
    if aggregate and portion and set(originals) != set(portion["expected"]):
        fail("POSITION_CHANGED", "首仓分批成员已变化")
    if aggregate and members and not portion:
        rule = contract(acct, step.intent)
        balances = {item["position_id"]: Decimal(item["lots"]) for item in members}
        if step.intent.original_fraction:
            amount = fractional_lots(sum(originals.values()), sum(balances.values()), step.intent, rule)
        elif step.target_lots and set(step.target_lots) == {step.trigger}:
            amount = Decimal(step.target_lots[step.trigger])
        elif step.intent.lots and not step.target_lots:
            amount = Decimal(step.intent.lots)
        else:
            fail("GROUP_SCOPE", "首仓退出须明确一个合计数量")
        allocation = distribute(amount, balances, rule)
        members = [dict(item, close_lots=str(allocation[item["position_id"]]))
                   for item in members if item["position_id"] in allocation]
    if portion and len(members) != len(portion["amounts"]):
        fail("POSITION_CHANGED", "缺少分批持仓")
    if frozen is not None and not frozen.keys() <= set(step.targets):
        fail("MANAGEMENT_CONFLICT", "全平信号触发时的持仓范围已变化")
    cancel_entry_on_exit(db, plan, spec, step)
    if not (members or pending_entries):
        if step.cancel_entry_remainder or frozen is not None:
            consume(db, acct, plan, step, "NO_POSITION_AT_EXIT")
        return None
    if not aggregate:
        members.sort(key=lambda item:item["position_id"])
    for other in spec.steps:
        if other.id == step.id or other.condition.scale:
            continue
        other_targets = set(other.targets or [other.trigger or other.intent.position_step])
        if step.intent.close_remaining and other.module!="protection" and other_targets <= set(step.targets):
            consume(db,acct,plan,other,"GROUP_EXIT_PRIORITY")
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
    if not row:
        row = m.ConditionState(plan_id=plan.id,version=plan.approved_version,step_id=step.id)
        db.add(row)
    if not spec.expires_at and not observation.get("execution_deadline"):
        observation=dict(observation,execution_deadline=now_ms()+30000)
    row.evidence = {**(row.evidence or {}), "trigger":observation, "targets":members, "exit_triggered":True}
    if aggregate:
        row.evidence = {**row.evidence, "aggregate_exit": True}
    if portion:
        row.evidence = {**row.evidence, "portion": portion}
    if pending_entries:
        row.evidence = {**row.evidence, "pending_entries": pending_entries}
    event(db,acct,"group_exit_started",{"step_id":step.id,**row.evidence},plan_id=plan.id)
    db.flush()
    return row


def advance(db,acct,plan,spec,step,row, *, reconcile_only=False):
    from .commands import register
    from .order_positions import resolve_position

    items = [dict(item) for item in row.evidence["targets"]]
    deadline = spec.bounded(row.evidence["trigger"].get("execution_deadline") or spec.expires_at or row.evidence["trigger"].get("observed_at",0)+30_000)
    pending_entries = list(row.evidence.get("pending_entries", []))
    for alias in tuple(pending_entries):
        from .entry_preparation import prepared
        from .handoff import verified_order
        from .pending_entry import manage

        at = now_ms()
        if at >= deadline:
            fail("EXIT_WINDOW_MISSED", "获批挂单仍待撤销或核对成交")
        index = next(i for i, entry in enumerate(spec.steps[:2]) if entry.id == alias)
        manage(db, acct, plan, spec, at, preparation=prepared(db, plan), leg=index, cancel_due=True)
        state = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
        evidence = state.evidence if state else {}
        if evidence.get("status") == "needs_review":
            fail("GROUP_EXIT_INCOMPLETE", "组内挂单撤销或抢先成交待核对")
        if position_id := evidence.get("position_id"):
            pos = db.get(m.Position, position_id)
            if pos.status != "closed":
                grant = owner(db, acct, position_id)
                if not grant or grant.plan_id != plan.id or grant.version != plan.approved_version:
                    fail("MANAGEMENT_CONFLICT", "组内成交持仓管理权已变化")
                order = verified_order(db, acct, pos)
                check_existing_tp(step, order)
                items.append(dict(close_lots=pos.remaining_lots, alias=alias, position_id=position_id,
                    ticket=pos.ticket, lots=pos.remaining_lots, generation=grant.generation, state="unsent"))
        elif not evidence.get("confirmed"):
            return True
        pending_entries.remove(alias)
        row.evidence = {**row.evidence, "pending_entries": pending_entries, "targets": items}

    def save_progress():
        row.evidence = {**row.evidence, "targets": [dict(item) for item in items]}

    for item in items:
        pid = item["position_id"]
        key = digest([plan.id,plan.approved_version,step.rule_id,pid])
        if step.portions:
            part = row.evidence["portion"]
            key = digest([acct.id, part["scope"], part["number"], pid])
        attempts = item.get("prior_commands", [])
        if attempts:
            key = digest([key, attempts[-1]])
        if item.get("review"):
            deadline = spec.bounded(item["retry_deadline"])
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
                save_progress()
                continue
            save_progress()
            fail("GROUP_EXIT_INCOMPLETE","请核对分笔回执后再处理余仓")
        if pos.status=="closed":
            item["state"]="closed"
            save_progress()
            if step.portions or row.evidence.get("aggregate_exit"):
                fail("POSITION_CHANGED", "持仓已由其他来源平仓，请核实余量后重分")
            continue
        if now_ms() >= deadline:
            fail("EXIT_WINDOW_MISSED", "整组退出仍有未发送目标，请重新审阅余仓")
        if reconcile_only:
            return False
        grant = owner(db,acct,pid)
        if (not grant or grant.plan_id!=plan.id or grant.version!=plan.approved_version or
                grant.generation!=item["generation"] or pos.ticket!=item["ticket"] or
                Decimal(pos.remaining_lots)!=Decimal(item["lots"])):
            fail("MANAGEMENT_CONFLICT","逐笔退出范围已变化")
        updates = {"position_step": item["alias"]}
        if row.evidence.get("aggregate_exit"):
            updates.update(lots=item["close_lots"], original_fraction=None)
        elif step.portions:
            updates["lots"] = item["close_lots"]
        elif step.target_lots:
            updates["lots"] = step.target_lots[item["alias"]]
        intent = step.intent.model_copy(update=updates)
        payload = resolve_position(db,acct,plan.id,plan.approved_version,intent)
        if Decimal(payload["lots"])!=Decimal(item.get("close_lots",item["lots"])):
            fail("POSITION_CHANGED","实际减仓量与触发时不符")
        cmd = register(db,acct,plan,spec,step.model_copy(update={"intent":intent}),payload,at=now_ms(),
            request_id="batch:"+key,command_step=child,intent_hash=key,deadline=deadline,
            evidence={"parent_step":step.id,"position_id":pid,"trigger_evidence":row.evidence["trigger"],
                      **({"retry_of":attempts[-1] if attempts else None,"review":item["review"],
                          "review_price":item["review_price"]} if item.get("review") else {})})
        item.update(command_id=cmd.id,state=cmd.state)
        save_progress()
        return True
    row.evidence={**row.evidence,"targets":items,"consumed":True,"confirmed":True,"exit_triggered":False}
    return False


def interrupt_touch_exit(db, acct, plan, step, reason):
    # Pausing entries would also cancel unrelated pending tickets. Stop only this rule.
    from .portions import remember

    remember(db, plan, step, consumed=True, exit_triggered=False, exit_interrupted=True, reason=reason)
    event(db, acct, "management_blocked",
          {"step_id": step.id, "reason": reason}, plan_id=plan.id)


def process(db,acct,plan,spec, *, selected=None, observation=None, reconcile_only=False):
    def priority(step):
        state=db.get(m.ConditionState,(plan.id,plan.approved_version,step.id))
        return (not (state and state.evidence.get("exit_triggered")),not step.intent.close_remaining,step.priority,step.id)

    for step in sorted((s for s in spec.steps if s.targets),key=priority):
        row = db.get(m.ConditionState,(plan.id,plan.approved_version,step.id))
        if row and row.evidence.get("consumed"):
            continue
        if step.portions:
            from .portions import blocked
            if (selected and selected != step) or blocked(db, plan, spec):
                continue
        if selected is not None and step.id!=selected.id:
            continue
        if step != selected and not (row and row.evidence.get("exit_triggered")):
            continue
        try:
            if not row or not row.evidence.get("exit_triggered"):
                if awaiting_tp_clearance(db, acct, plan, spec, step):
                    continue
                row = freeze(db,acct,plan,spec,step,observation)
            if row and advance(db,acct,plan,spec,step,row, reconcile_only=reconcile_only or bool(step.portions and not selected)):
                return True
        except CapabilityError as error:
            if row and error.code == "EXIT_WINDOW_MISSED":
                row.evidence = {**row.evidence, "reason": error.code, "window_missed": True}
            if error.code not in {"QUOTE_STALE","SPREAD_LIMIT","DEPENDENCY_PENDING"}:
                if step.portions:
                    from .portions import suspend
                    suspend(db, acct, plan, step, error.code)
                    continue
                if spec.touch and step.module == "exit":
                    interrupt_touch_exit(db, acct, plan, step, error.code)
                    return True
                if row and step.exit_window_seconds:
                    row.evidence = {**row.evidence,"consumed":True,"exit_triggered":False,
                                    "exit_interrupted":True,"reason":error.code}
                    if plan.state=="active":
                        plan.state="paused_entries"
                else:
                    plan.state="stopped"
                event(db,acct,"management_blocked",{"step_id":step.id,"reason":error.code},plan_id=plan.id)
            return True
    return False
