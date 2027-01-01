"""Review and commit entire holdings under the caller's account row lock."""
from decimal import Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms, uid
from . import models as m
from . import positions, revisions
from .domain import ACTIVE, blockers, digest, fail, order_hash
from .schemas import PlanSpec


def live(acct, ticket):
    matches = [o for o in acct.snapshot.get("orders", []) if o["ticket"] == ticket]
    if len(matches) != 1 or matches[0]["status"] != "position":
        fail("POSITION_CHANGED", "需要唯一已成交持仓")
    order = matches[0]
    if Decimal(order["sl"]) <= 0:
        fail("STOP_REQUIRED", "持仓必须已有止损")
    return order


def verified_order(db, acct, pos):
    if acct.snapshot.get("reconcile_next_snapshot"):
        fail("DEPENDENCY_PENDING", "等待券商快照确认上一笔回执")
    order = live(acct, pos.ticket)
    if not positions.same_order(pos, order, positions.current_openings(db, acct, [pos])):
        fail("POSITION_CHANGED", "持仓身份或余量已变化")
    if order_hash(order) != order_hash(expected_position(db, acct, pos)):
        fail("MANUAL_POSITION_CONFLICT", "保护或余量与券商回执不符")
    return order


def expected_position(db, acct, pos):
    # Only confirmed commands from the actual assignment intervals count.
    expected = pos.anchor
    managed = (select(m.Command.id).join(m.Assignment,
        (m.Assignment.plan_id == m.Command.plan_id) & (m.Assignment.version == m.Command.version))
        .where(m.Assignment.position_id == pos.id, m.Assignment.account_id == acct.id,
               m.Command.account_id == acct.id, m.Command.state == "succeeded"))
    linked = select(m.PositionOrder.command_id).where(m.PositionOrder.account_id==acct.id,m.PositionOrder.position_id==pos.id)
    commands=db.scalars(select(m.Command).where(m.Command.account_id==acct.id,m.Command.state=="succeeded",
        m.Command.id.in_(managed.union(linked))).order_by(m.Command.updated_at,m.Command.id))
    for cmd in commands:
        if cmd.payload.get("ticket") != expected["ticket"]:
            continue
        if cmd.payload["action"] == "modify":
            receipt = cmd.result["order"]
            if receipt.get("status") == "pending":
                continue  # An amendment before activation is not the live position.
            expected = receipt
            if (pos.anchor.get("scale_extended") and expected["ticket"] == pos.anchor["ticket"]
                    and Decimal(pos.remaining_lots) == Decimal(pos.anchor["lots"])):
                expected = {**expected, "lots": pos.anchor["lots"]}
        elif cmd.payload["action"] == "close":
            expected = cmd.result.get("remaining_order")
            if not expected:
                fail("POSITION_CLOSED", "持仓已平仓")
    return expected


def external_anchor(order, ref):
    stop = ref.original_sl if ref.risk_basis == "specified" else order["sl"]
    direction = 1 if order["order_type"] == "buy" else -1
    if ref.risk_basis != "unknown" and (Decimal(stop) <= 0 or
            direction * (Decimal(order["open_price"]) - Decimal(stop)) <= 0):
        fail("ORIGINAL_R_UNKNOWN", "原始止损方向无效，可指定正确基准或使用价格条件")
    return {**order, "risk_basis": ref.risk_basis, "lots_basis": ref.lots_basis,
            "risk_sl": stop if ref.risk_basis != "unknown" else None}


def binding(db, acct, plan, spec, alias):
    if alias in spec.external:
        ref = spec.external[alias]
        positions.require_unclaimed(db,acct,ref.ticket,plan.id)
        order = live(acct, ref.ticket)
        if order["symbol"] != ref.symbol or order_hash(order) != ref.expected_order_hash:
            fail("POSITION_CHANGED", "托管持仓已变化")
        if db.scalar(select(m.Position.id).where(m.Position.account_id == acct.id,
                m.Position.ticket == ref.ticket, m.Position.status != "closed")):
            fail("MANAGEMENT_CONFLICT", "请从已有计划转交")
        return order, None, None
    pos = db.scalar(select(m.Position).where(m.Position.account_id == acct.id,
        m.Position.id == spec.positions[alias]).with_for_update())
    grant = revisions.owner(db, acct, pos.id) if pos else None
    if pos and not grant and alias not in spec.takeover:
        previous = db.scalar(select(m.Assignment).where(m.Assignment.position_id == pos.id,
            m.Assignment.account_id == acct.id).order_by(m.Assignment.generation.desc()))
        if previous and db.scalar(select(m.Event.id).where(m.Event.account_id == acct.id,
                m.Event.plan_id == previous.plan_id, m.Event.kind == "management_released")):
            return verified_order(db, acct, pos), pos, previous
    source = db.get(m.Plan, grant.plan_id) if grant else None
    ref = spec.takeover.get(alias)
    if (not grant or grant.version != source.approved_version or source.account_id != acct.id
            or (ref and (source.id == plan.id or (source.id, grant.version, grant.generation)
                         != (ref.plan_id, ref.version, ref.generation)))
            or (not ref and source.id != plan.id)):
        fail("MANAGEMENT_CONFLICT", "管理计划、版本或授权代次已变化")
    if source.id != plan.id:
        from .coordination import pending_risk
        origin = db.get(m.Revision, (source.id, source.approved_version))
        if origin and origin.spec.get("entry_policy") and pending_risk(db, acct, source):
            fail("RECONCILIATION_REQUIRED", "来源计划仍有余挂或未决指令，暂不能转交")
    if source.state not in {"approved", "active", "paused_entries", "stopped", "expired", "direct"}:
        fail("PLAN_STOPPED", "来源计划尚不可转交")
    return verified_order(db, acct, pos), pos, grant


def same_action(step, *, for_management_rules=False, positions=None):
    # A new alias or the removal of an already filled entry dependency
    # must not let a completed exit execute a second time.
    if step.module == "add":
        # Scope is the group. Editing the alias, reference quote or ordering
        # cannot create a second execution of the same scale-in.
        intent = step.intent.model_copy(update={"price":None})
        return revisions.signature(step.model_copy(update={"intent":intent,"trigger":"holding","after":None,"priority":0}))
    # Every group exit covers the entire validated group. The caller keys by
    # the actual trigger position. Neither member aliases nor order are identity.
    if step.targets and not step.exit_scope:
        step = step.model_copy(update={"trigger":"holding", "targets":["whole_group"]})
    if step.exit_scope:
        positions = positions or {}
        targets = {alias: positions.get(alias, alias) for alias in step.targets}
        step = step.model_copy(update={"trigger": targets[step.trigger], "targets": sorted(targets.values()),
            "target_lots": {targets[k]: format(Decimal(v).normalize(), "f") for k, v in step.target_lots.items()}})
    updates = {"position_step": "holding"}
    if for_management_rules and not step.targets:
        # Limits govern dispatch, but changing them must never replay a partial exit.
        updates.update(rule_version="rule", max_spread="0", max_deviation="0", max_loss_usd="0")
    intent = step.intent.model_copy(update=updates)
    return revisions.signature(step.model_copy(update={"intent": intent, "after": None, "priority": 0}))


def effective_rules(db, grant, revision):
    spec = PlanSpec.model_validate(revision.spec)
    if spec.touch:
        from .entry_preparation import prepared
        from .touch import expand
        parent = db.get(m.Plan, grant.plan_id)
        if parent.approved_version == grant.version:
            prep = prepared(db, parent)
            if prep and prep.value.get("watch_v1"):
                return expand(db, parent, spec)
    return spec


def inherited_ids(db, plan, spec):
    """Map each approved rule to its actual holding even if aliases are renamed."""
    ids = {}
    if not spec.positions:
        return ids
    selections = {pid: alias for alias,pid in spec.positions.items()}
    rows = db.execute(select(m.Assignment, m.Revision).join(m.Revision,
        (m.Revision.plan_id == m.Assignment.plan_id) & (m.Revision.version == m.Assignment.version))
        .where(m.Assignment.account_id == plan.account_id, m.Assignment.position_id.in_(selections))
        .order_by(m.Assignment.generation))
    for grant, revision in rows:
        if revision.spec.get("schema_version") != 2:
            continue
        for step in effective_rules(db, grant, revision).steps:
            alias = step.trigger or step.intent.position_step
            if not alias:
                continue
            binding = db.get(m.ConditionState, (grant.plan_id, grant.version, alias))
            if binding and binding.evidence.get("position_id") == grant.position_id:
                mapped = {}
                if step.exit_scope:
                    for ref in step.targets:
                        state = db.get(m.ConditionState, (grant.plan_id, grant.version, ref))
                        if state and state.evidence.get("position_id"):
                            mapped[ref] = state.evidence["position_id"]
                ids.setdefault((selections[grant.position_id], same_action(step,
                    for_management_rules=bool(spec.management_rules), positions=mapped)), step.rule_id)
    return ids


def prior_rules(db, acct, pos, grant, selected=None, *, for_management_rules=False, carry=None):
    spec = effective_rules(db, grant, db.get(m.Revision, (grant.plan_id, grant.version)))
    states = {s.step_id:s.evidence for s in db.scalars(select(m.ConditionState).where(
        m.ConditionState.plan_id == grant.plan_id, m.ConditionState.version == grant.version))}
    settled = set(db.scalars(select(m.Command.step_id).where(m.Command.plan_id == grant.plan_id,
        m.Command.version == grant.version, m.Command.state == "succeeded")))
    interrupted = set()
    steps_by_id = {step.id: step for step in spec.steps}
    for step in spec.steps:
        if step.condition.scale and states.get(step.id,{}).get("command"):
            fail("RECONCILIATION_REQUIRED","请先暂停新增并核实加仓挂单及在途指令")
        if step.condition.scale and states.get(step.id,{}).get("group")==pos.group_id:
            members=set(db.scalars(select(m.Position.id).where(m.Position.group_id==pos.group_id,
                m.Position.account_id==acct.id,m.Position.status!="closed")))
            if members-set(selected or ()):
                fail("SHARED_DEPENDENCY","请一起审阅加仓交易组")
    for key,e in states.items():
        if (e.get("flat_signal") or e.get("exit_signal")) and not e.get("consumed") and not e.get("exit_triggered") and not e.get("window_missed"):
            fail("RECONCILIATION_REQUIRED", "平仓信号已命中，请先核对执行结果")
        if e.get("portion") and not e.get("consumed"):
            from .portions import settled as portion_settled
            row = db.get(m.ConditionState,(grant.plan_id,grant.version,key))
            if not e.get("portion_blocked") or not portion_settled(db,row):
                fail("RECONCILIATION_REQUIRED", "分批尚有未核对的份额")
            interrupted.add(key)
            continue
        if not e.get("exit_triggered") or e.get("consumed") or key in settled:
            continue
        step = steps_by_id.get(key)
        if not step:
            fail("RECONCILIATION_REQUIRED", "存在未结算的触发信号")
        from .triggers import trigger_blocks
        if trigger_blocks(db, grant.plan_id, grant.version, step, e):
            fail("RECONCILIATION_REQUIRED", "存在未结算的触发信号")
        targets=e.get("targets",[])
        if not targets:
            continue
        source=db.get(m.Plan,grant.plan_id)
        if source.state!="stopped" or not (e.get("window_missed") or any(t.get("state") in {"rejected","expired"} for t in targets)):
            fail("RECONCILIATION_REQUIRED", "存在未结算的触发信号")
        for item in targets:
            member=db.get(m.Position,item["position_id"])
            if not member or member.account_id!=acct.id:
                fail("POSITION_CHANGED","无法核对退出范围")
            if member.status!="closed" and member.id not in (selected or ()):
                fail("SHARED_DEPENDENCY","请一起审阅所有未平持仓")
            if item.get("command_id"):
                cmd=db.get(m.Command,item["command_id"])
                if (not cmd or cmd.plan_id!=grant.plan_id or cmd.version!=grant.version
                        or cmd.state!=item["state"] or cmd.state not in {"succeeded","rejected","expired"}
                        or (cmd.state=="succeeded" and not item.get("confirmed"))):
                    fail("RECONCILIATION_REQUIRED","请逐笔核对分批结果")
        interrupted.add(key)
    aliases = {k for k,v in states.items() if v.get("position_id") == pos.id}
    if spec.attached:
        aliases.add("holding")
    origin = db.get(m.Command, pos.origin_key)
    if origin and origin.plan_id == grant.plan_id:
        aliases.add(origin.step_id)
    if not aliases:
        fail("POSITION_CHANGED", "无法核实原始持仓引用")
    selected = set(selected or ())

    def ref_position(ref):
        if not ref:
            return None
        state = states.get(ref)
        if state and state.get("position_id"):
            return state["position_id"]
        return spec.positions.get(ref)

    for alias in aliases:
        source = states.get(alias, {})
        original = steps_by_id.get(alias)
        guard = source.get("fill_guard")
        if original and original.condition.capture and original.condition.capture.protect_fill:
            guard = dict(version=grant.version, step_id=alias, state={
                k: source[k] for k in ("fill_checked", "trigger_bar_start", "initial_sl", "confirmed_sl",
                    "protection_sl", "breakout_atr", "breakout_bar", "protection_revision",
                    "protection_status", "protection_command_id", "status") if k in source})
        if not guard or guard["state"].get("protection_status") in {"done","no_improvement"}:
            continue
        evidence = guard["state"]
        if carry is not None and evidence.get("protection_status") == "failed":
            failed = db.get(m.Command, evidence.get("protection_command_id"))
            if (failed and failed.plan_id == grant.plan_id and failed.version == grant.version
                    and failed.state in {"rejected", "expired"} and failed.payload.get("ticket") == pos.ticket):
                # Only a newly reviewed revision may authorize another attempt.
                guard = {**guard, "state": {**evidence, "protection_retry": failed.id,
                    "protection_status": "waiting", "status": "protection_pending",
                    "protection_command_id": None}}
                evidence = guard["state"]
        if (carry is None or carry or grant.ended_at or source.get("position_id") != pos.id
                or not evidence.get("fill_checked") or not evidence.get("initial_sl")
                or evidence.get("trigger_bar_start") is None or evidence.get("protection_command_id")
                or evidence.get("status") == "needs_review"
                or evidence.get("protection_status") in {"failed","sent","disabled"}):
            fail("SHARED_DEPENDENCY", "成交柱保护尚未确认，请保留当前值守至核实后再交接")
        carry.update(guard)
    for step in spec.steps:
        if step.trigger or step.targets:
            affected = {ref_position(ref) for ref in [step.trigger,*step.targets,step.id]}
            affected.discard(None)
            affected = {pid for pid in affected if db.get(m.Position,pid).status!="closed"}
            if pos.id in affected and not affected.issubset(selected):
                fail("SHARED_DEPENDENCY", "整组规则涵盖其他持仓，请选择完整关联范围")
        if step.after and step.after not in spec.positions:
            before = next(s for s in spec.steps if s.id == step.after)
            before_settled_entry = before.module == "entry" and bool(
                states.get(before.id, {}).get("position_id"))
            if not before_settled_entry:
                before_pos = ref_position(before.trigger or before.intent.position_step) or ref_position(before.id)
                step_pos = ref_position(step.trigger or step.intent.position_step) or ref_position(step.id)
                if before_pos and step_pos and before_pos != step_pos:
                    if before_pos in selected or step_pos in selected:
                        if not {before_pos, step_pos}.issubset(selected):
                            fail("SHARED_DEPENDENCY", "规则依赖另一笔持仓")
                    elif before.intent.position_step and step.intent.position_step:
                        if (step.intent.position_step in aliases) != (before.intent.position_step in aliases):
                            fail("SHARED_DEPENDENCY", "规则依赖另一笔持仓")
        if step.intent.action == "open" and step.module != "add":
            settled_entry = states.get(step.id, {}).get("position_id")
            if not settled_entry and step.id not in aliases:
                fail("SHARED_DEPENDENCY", "请核对来源计划的其他入场责任")
    rules = {}
    mapped = {alias: pid for alias in states if (pid := ref_position(alias))}
    for step in spec.steps:
        if step.id in interrupted:
            rules[same_action(step, for_management_rules=for_management_rules, positions=mapped)] = dict(step_id=step.id,rule_id=step.rule_id,module=step.module,
                state="interrupted",targets=states[step.id].get("targets",[]))
            continue
        if (step.trigger or step.intent.position_step) not in aliases:
            continue
        state = states.get(step.id, {})
        from .protection import settled_once
        if outcome := settled_once(db, acct, step, pos.id):
            rules[same_action(step, for_management_rules=for_management_rules, positions=mapped)] = dict(
                step_id=step.id, rule_id=step.rule_id, module=step.module, **outcome)
            continue
        command = db.scalar(select(m.Command).where(m.Command.account_id == acct.id,
            m.Command.plan_id == grant.plan_id, m.Command.version == grant.version, m.Command.step_id == step.id))
        if command and command.state in {"rejected","expired"}:
            from .triggers import command_outcome
            if command_outcome(command) in {"not_sent","rejected"}:
                rules[same_action(step, for_management_rules=for_management_rules, positions=mapped)] = dict(step_id=step.id, rule_id=step.rule_id, module=step.module,
                    command_id=command.id, state=command.state)
                continue
        if command and command.state != "succeeded":
            fail("RECONCILIATION_REQUIRED", "请先核实未完成指令")
        rules[same_action(step, for_management_rules=for_management_rules, positions=mapped)] = dict(step_id=step.id, rule_id=step.rule_id, module=step.module,
            group_exit=bool(step.targets), command_id=command.id if command else state.get("command_id"),
            state="completed" if command or state.get("confirmed") or state.get("consumed") else "removed")
    return rules


def scope_change(db, plan, step, selected):
    """Bind the amendment digest to the previous group and its actual holdings."""
    old_members = set()
    if plan.approved_version:
        revision = db.get(m.Revision, (plan.id, plan.approved_version))
        old_step = next((s for s in revision.spec["steps"] if s["id"] == step.id), None)
        if old_step:
            for alias in old_step.get("targets", []):
                state = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
                if state and state.evidence.get("position_id"):
                    old_members.add(state.evidence["position_id"])
            prior = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
            if prior and any(prior.evidence.get(k) for k in ("consumed","exit_signal","exit_triggered","flat_signal","portion")):
                fail("RULE_CONSUMED", "已结束的整组条件不能随新增持仓重新启用")
    before = [h for h in selected.values() if h["position_id"] in old_members]
    after = [selected[alias] for alias in step.targets]
    return dict(previous_count=len(before), count=len(after),
                previous_lots=str(sum(Decimal(h["lots"]) for h in before)),
                lots=str(sum(Decimal(h["lots"]) for h in after)),
                added=[h["ticket"] for h in after if h["position_id"] not in old_members],
                reference=selected[step.trigger]["ticket"] if step.condition.source == "mt4_r_v1"
                or step.condition.kind in {"after_bars","drawdown_r"} else None)


def source_control(db, acct, pid):
    from .service import plan

    row = plan(db, acct, pid)
    gate = db.get(m.PlanControl, pid)
    return dict(state=row.state, approved_version=row.approved_version, version=row.version,
                add_rules=gate.facts.get("add_rules", {}) if gate else {},
                control_seq=gate.sequence if gate else 0, add_control=gate.facts.get("add") if gate else None)


def verify_inherited_add(db, source, spec, step, prior, selected):
    original = db.get(m.Plan, source)
    approved = PlanSpec.model_validate(db.get(m.Revision, (source, original.approved_version)).spec)
    old = next((s for s in approved.steps if s.id == prior["step_id"]), None)
    limits = ("max_adds", "add_deadline", "group_budget_usd", "max_account_risk_usd",
              "expires_at", "management_end", "group_external")
    if (not old or old.after != step.after or old.priority != step.priority
            or old.intent != step.intent or old.condition != step.condition
            or any(getattr(approved, k) != getattr(spec, k) for k in limits)
            or any(item["from_plan"] != source for item in selected.values())
            or (approved.positions and set(approved.positions.values()) != set(spec.positions.values()))):
        fail("WATCH_POLICY", "转交不能改变原加仓范围、依赖、期限、次数或预算")


def review_batch(db, acct, plan, spec, at, result):
    issues = result["issues"]
    result["group_external"] = spec.group_external
    selected = result["holdings"] = {}
    if plan.state not in {"draft", "active", "approved", "paused_entries","expired","stopped"} or plan.approved_version == plan.version:
        issues.append("PLAN_NOT_AMENDABLE")
    if spec.management_due(at):
        issues.append("PLAN_EXPIRED")
    if acct.snapshot.get("reconcile_next_snapshot") or db.scalar(select(m.Command.id).where(
            m.Command.account_id == acct.id, m.Command.state.in_(ACTIVE))):
        issues.append("RECONCILIATION_REQUIRED")
    owned = set(db.scalars(select(m.Assignment.position_id).where(m.Assignment.account_id == acct.id,
        m.Assignment.plan_id == plan.id, m.Assignment.ended_at.is_(None))))
    if plan.state in {"expired","stopped"} and not owned:
        issues.append("PLAN_NOT_AMENDABLE")
    if not owned.issubset(spec.positions.values()) or spec.attached:
        issues.append("INCOMPLETE_SCOPE")
    anchors, orders, remaining, previous = {}, {}, {}, {}
    side = None
    for alias in sorted(spec.positions.keys() | spec.external.keys(), key=lambda a: spec.positions.get(a,a)):
        try:
            order, pos, grant = binding(db, acct, plan, spec, alias)
            pair = (order["symbol"], order["order_type"])
            if spec.management_rules and pair != (spec.management_rules.symbol, spec.management_rules.side):
                fail("INCOMPATIBLE_POSITION", "持仓品种和方向须与管理计划一致")
            if side and side != pair:
                fail("INCOMPATIBLE_POSITION", "只可选择同品种同方向持仓")
            side = pair
            anchor = pos.anchor if pos else external_anchor(order, spec.external[alias])
            anchors[alias], orders[alias] = anchor, order
            remaining[alias] = Decimal(order["lots"])
            carry = {}
            previous[alias] = prior_rules(db, acct, pos, grant, spec.positions.values(),
                                          for_management_rules=bool(spec.management_rules),
                                          carry=carry if grant.plan_id == plan.id else None) if pos else {}
            selected[alias] = dict(fill_guard=carry or None, ticket=order["ticket"], order_hash=order_hash(order),
                opened=order.get("open_time") or order["broker_time"], lots=order["lots"], sl=order["sl"], tp=order["tp"],
                original_lots=anchor["lots"], entry=anchor["open_price"], initial_sl=anchor.get("risk_sl", anchor["sl"]),
                lots_basis=anchor.get("lots_basis", "entry" if pos and pos.source_plan_id else "adoption"),
                basis=anchor.get("risk_basis", "entry" if pos and pos.source_plan_id else "adoption"),
                position_id=pos.id if pos else None, generation=grant.generation if grant else 0,
                source_control=source_control(db, acct, grant.plan_id) if grant else None,
                from_plan=grant.plan_id if grant else None, prior=list(previous[alias].values()))
        except CapabilityError as err:
            selected[alias] = {"issue":err.code}
            issues.append(err.code)
    if issues:
        return result
    completed, seen, scale_groups = set(), set(), set()
    try:
        from .entry_preparation import check_stop_account
        inherited = {}
        for alias, item in selected.items():
            if guard := item.get("fill_guard"):
                origin = db.get(m.Revision,(plan.id,guard["version"]))
                cap = next((s.condition.capture for s in PlanSpec.model_validate(origin.spec).steps
                            if s.id == guard["step_id"]), None) if origin else None
                if not cap:
                    fail("RECONCILIATION_REQUIRED", "原成交柱保护来源待核对")
                inherited[alias] = cap.timeframe
        check_stop_account(acct,spec,inherited=inherited)
        from .watch_policy import enabled as watch_enabled
        from .watch_policy import protection_revision
        watch_edit = watch_enabled(acct) and protection_revision(db, acct, plan, spec, orders, selected, at, result)
        if not watch_edit and plan.approved_version:
            from .coordination import pending_risk
            if db.get(m.Revision, (plan.id, plan.approved_version)).spec.get("entry_policy") and pending_risk(db, acct, plan):
                fail("RECONCILIATION_REQUIRED", "原入场仍有余挂或未决指令")
        if watch_edit:
            result["watch_protection"] = True
            result["account_generation"] = acct.generation
        for step in spec.steps:
            if watch_enabled(acct) and not watch_edit and not (
                step.condition.kind == "immediate" and step.intent.action in {"close", "modify", "cancel"}
            ):
                alias = step.trigger or step.intent.position_step
                key = same_action(step, positions=spec.positions,
                                  for_management_rules=bool(spec.management_rules and not step.targets))
                prior = previous.get(alias, {}).get(key)
                allowed = {"removed"} if step.module == "add" or step.targets else {"removed", "completed"}
                if not prior or prior["state"] not in allowed or (step.targets and not step.exit_scope
                        and len({item["from_plan"] for item in selected.values()}) != 1):
                    fail("WATCH_POLICY", "接管只可保留原有自动规则，请核对持仓和保护")
                if step.module == "add":
                    verify_inherited_add(db, selected[alias]["from_plan"], spec, step, prior, selected)
            if step.targets:
                from .group_exit import preview
                from .portions import changed_scope
                change = changed_scope(db,acct,spec,step) if step.portions else None
                check = preview(db,acct,spec,step,anchors,orders,at, reset_scope=bool(change))
                if change:
                    check["allocation_change"] = change
                if step.exit_scope and (step.exit_window_seconds or (spec.management_rules and any(
                        rule.group_key == step.id for rule in spec.management_rules.rules))):
                    change = scope_change(db, plan, step, selected)
                    check["scope_change"] = change
                    if change["previous_count"] and change["added"]:
                        for rules in previous.values():
                            for entry in rules.values():
                                if entry["step_id"] == step.id and entry["state"] == "removed":
                                    entry["state"] = "expanded"
                if step.intent.original_fraction or step.target_lots:
                    for item in check["targets"]:
                        if item.get("future"):
                            continue
                        key = item["alias"]
                        remaining[key] -= Decimal(item["lots"])
                        rule = revisions.contract(acct, step.intent)
                        if remaining[key] < 0 or (remaining[key] and (
                                remaining[key] < Decimal(rule["lot_min"]) or remaining[key] % Decimal(rule["lot_step"]))):
                            fail("SHARE_UNEXECUTABLE", "整组及逐笔减仓合计超出有效余量")
                old = previous[step.trigger].get(same_action(step, positions=spec.positions))
                if old and old["state"]=="removed":
                    old["state"]="kept"
                    check["change"]="kept"
                result["steps"].append(check)
                if check["state"] == "immediate":
                    result["immediate"].append(step.id)
                seen.update((a,step.rule_id) for a in step.targets if a in orders)
                continue
            if step.condition.scale:
                from .scale_review import review as scale_review
                check = scale_review(db,acct,spec,step,at,anchor=anchors[step.trigger])
                key = check["group_id"] or ("external" if spec.group_external else step.trigger)
                if key in scale_groups:
                    fail("ADD_CONFIGURATION","同一交易组共用一套加仓规则")
                scale_groups.add(key)
                old = previous.get(step.trigger,{}).get(same_action(step))
                if old:
                    old["state"]="kept"
                seen.add((step.trigger,step.rule_id))
                result["steps"].append(check)
                continue
            if step.module == "add":
                from .group_risk import evaluate
                old = previous.get(step.trigger,{}).get(same_action(step))
                if old and old["state"] in {"completed","expired","rejected"}:
                    fail("RULE_CONSUMED","该加仓机会已结算，请删除重复规则")
                if old:
                    old["state"]="kept"
                _, check = evaluate(db, acct, plan, spec, step, preview=True)
                if db.scalar(select(m.RuleRun.id).where(m.RuleRun.account_id==acct.id,
                        m.RuleRun.rule_id==step.rule_id,m.RuleRun.target_id==check["group_id"])):
                    fail("RULE_CONSUMED","该加仓机会已结算，请删除重复规则")
                if check["state"] == "immediate" and not (step.after and step.after not in completed):
                    result["immediate"].append(step.id)
                else:
                    check["state"] = "waiting"
                seen.add((step.trigger, step.rule_id))
                result["steps"].append(check)
                continue
            alias = step.intent.position_step
            from .managed_exit import supported
            broker_tp = step.module == "protection" and step.intent.action == "modify" and step.intent.tp is not None and step.condition.kind == "immediate"
            if (alias not in orders or step.intent.symbol != orders[alias]["symbol"] or step.trigger or step.targets
                    or step.module not in {"protection","exit"} or
                    not supported(step)):
                fail("UNSUPPORTED_RULE", "请指定持仓及价位或 R 条件")
            if step.condition.source == "mt4_r_v1" and selected[alias]["basis"] == "unknown":
                fail("ORIGINAL_R_UNKNOWN", "请使用价格条件或明确指定原始止损")
            key = same_action(step, for_management_rules=bool(spec.management_rules))
            if (alias,key) in seen:
                fail("DUPLICATE_RULE", "同一持仓不可重复执行相同规则")
            seen.add((alias,key))
            old = previous[alias].get(key)
            if watch_edit and broker_tp:
                old = None
            detail = ({"label":"券商止盈", "tp":step.intent.tp, "current_tp":orders[alias]["tp"],
                       "lots":orders[alias]["lots"]} if broker_tp else revisions.level_details(anchors[alias], step))
            check = dict(step_id=step.id, rule_id=step.rule_id, module=step.module,
                         alias=alias, change="kept" if old else "added", **detail)
            result["steps"].append(check)
            if old and old["rule_id"] and old["rule_id"] != step.rule_id:
                fail("MANAGEMENT_CONFLICT", "管理规则已变化，请重新生成草稿")
            if alias in spec.positions:
                run = db.scalar(select(m.RuleRun).where(m.RuleRun.account_id == acct.id,
                    m.RuleRun.target_id == spec.positions[alias], m.RuleRun.rule_id == step.rule_id))
                if run:
                    cmd = db.get(m.Command, run.command_id) if run.command_id else None
                    if not cmd or cmd.state != "succeeded":
                        fail("RECONCILIATION_REQUIRED", "旧规则执行结果待核对")
                    check.update(state="completed", command_id=cmd.id)
                    completed.add(step.id)
                    continue
            if (old and old["state"] in {"rejected", "expired"} and step.condition.managed_exit
                    and step.condition.managed_exit.protection and step.condition.managed_exit.protection.once_at):
                fail("RULE_CONSUMED", "原一次保护已拒绝或过期，请移除或重新设置条件")
            if old and old["state"] == "completed":
                check.update(state="completed", command_id=old["command_id"])
                completed.add(step.id)
                continue
            if old:
                old["state"] = "kept"
            remaining[alias] = revisions.check_action(acct, at, anchors[alias], orders[alias],
                step, remaining[alias], completed, check, result, db=db, position_id=spec.positions.get(alias),
                defer_levels=watch_edit and not result.get("excluded_pending"))
        if set(orders) != {a for a,k in seen}:
            fail("INCOMPLETE_SCOPE", "每笔持仓都需要明确管理规则")
    except CapabilityError as err:
        issues.append(err.code)
        return result
    from .portions import queue_review
    result.update(queue_review(spec, result["steps"]))
    result["review_digest"] = digest(result)
    return result


def accept_batch(db, acct, plan, revision, check):
    from .service import event, plan_view

    if check.get("watch_protection"):
        from .workflow_actions import require_format
        if acct.snapshot.get("gateway_workflow") != 14:
            fail("CLIENT_UPDATE_REQUIRED", "等待支持逐票保护的交易网关")
        require_format(db, 14)
    if check.get("excluded_pending"):
        from .watch_scope import approve
        return approve(db, acct, plan, revision, check)
    if any(h.get("fill_guard") for h in check["holdings"].values()):
        from .workflow_actions import require_v2
        require_v2(db)
    at, batch = now_ms(), uid()
    sources = set()
    origins = set()
    spec = PlanSpec.model_validate(revision.spec)
    from .portions import approve_reset
    for source_id in {v.get("from_plan") for v in check["holdings"].values()} - {None,plan.id}:
        source = db.get(m.Plan,source_id)
        if source and source.account_id==acct.id and source.approved_version:
            prior = db.get(m.Revision,(source.id,source.approved_version))
            if any(s.get("portions") for s in prior.spec["steps"]):
                snapshot = plan_view(db,source).get("allocation")
                if snapshot:
                    event(db,acct,"allocation_at_handoff",{**snapshot,"historical":True},
                          plan_id=source.id,key=f"allocation-at-handoff:{source.id}:{source.approved_version}")
    new_group = None
    groups = {}
    for alias, item in check["holdings"].items():
        order = live(acct, item["ticket"])
        if item["position_id"]:
            pos = db.get(m.Position, item["position_id"])
            prior = db.get(m.Assignment, (acct.id, pos.id, item["generation"]))
            origins.add((prior.plan_id, prior.version))
            released = prior.ended_at is not None
            if not released:
                prior.ended_at = at
            db.flush()
            grant = m.Assignment(account_id=acct.id, plan_id=plan.id, position_id=pos.id, version=plan.version,
                generation=prior.generation+1, started_at=at, handoff_id=batch)
            db.add(grant)
            if not released and prior.plan_id != plan.id:
                sources.add(prior.plan_id)
                for state in db.scalars(select(m.ConditionState).where(m.ConditionState.plan_id == prior.plan_id,
                        m.ConditionState.version == prior.version)):
                    if state.evidence.get("position_id") == pos.id:
                        state.evidence = {**state.evidence, "transferred_to": plan.id}
                event(db, acct, "position_transferred", dict(handoff_id=batch, to_plan=plan.id,
                    position_id=pos.id, ticket=pos.ticket, lots=pos.remaining_lots), plan_id=prior.plan_id)
        else:
            pos = positions.attach_external(db, acct, plan, order, group=new_group)
            if spec.group_external and new_group is None:
                new_group = db.get(m.TradingGroup, pos.group_id)
            pos.anchor = external_anchor(order, spec.external[alias])
            revisions.owner(db, acct, pos.id).handoff_id = batch
        db.add(m.ConditionState(plan_id=plan.id, version=plan.version, step_id=alias,
            evidence=dict(anchor=pos.anchor, portion_basis=pos.remaining_lots, position_id=pos.id, ticket=pos.ticket, filled=True,
                          confirmed=True, consumed=True, handoff_id=batch, fill_guard=item.get("fill_guard"))))
        groups[alias] = pos.group_id
        event(db, acct, "position_received", dict(handoff_id=batch, from_plan=item["from_plan"],
            position_id=pos.id, ticket=pos.ticket), plan_id=plan.id)
    for action in check["steps"]:
        if action["module"] == "add":
            db.get(m.TradingGroup, action["group_id"] or groups[action["alias"]]).budget = action["budget"]
        if action["state"] in {"completed","preserved"}:
            db.add(m.ConditionState(plan_id=plan.id, version=plan.version, step_id=action["step_id"],
                evidence=dict(confirmed=True, consumed=True, command_id=action.get("command_id"), handoff_id=batch)))
    db.flush()
    from .scale_engine import inherit
    inherit(db,plan,spec,origins)
    approve_reset(db, acct, plan, check)
    from .protection import inherit_progress
    for origin in origins:
        inherit_progress(db, plan, spec, origin)
    from .workflow_actions import advance_if_tracked
    for pid in sorted(sources):
        if pid != plan.id:
            advance_if_tracked(db, db.get(m.Plan, pid))
        if not db.scalar(select(m.Assignment.position_id).where(m.Assignment.plan_id == pid,
                m.Assignment.account_id == acct.id, m.Assignment.ended_at.is_(None))):
            source_plan = db.get(m.Plan, pid)
            if source_plan.state != "direct":
                source_plan.state = "transferred"
    revision.approved_at = at
    plan.approved_version = plan.version
    if check.get("watch_protection"):
        from .workflow_actions import record
        record(db, plan, watch_protection_version=plan.version)
    else:
        advance_if_tracked(db, plan)
    if plan.state != "paused_entries":
        plan.state = "active"
    if sources:
        event(db, acct, "handoff_completed", {"handoff_id":batch, "sources":sorted(sources)}, plan_id=plan.id,
              key="handoff:"+batch)
    event(db, acct, "plan_applied", {**check, "handoff_id":batch}, plan_id=plan.id)
    db.flush()
    return plan_view(db, plan)


def release_review(db, acct, q):
    from .service import plan
    from .workflow_actions import withdrawn

    row = plan(db, acct, q.plan_id)
    from .watch_scope import current
    scope = current(db, row) if row.approved_version else None
    if (row.state not in {"active", "approved", "paused_entries", "stopped", "expired"}
            or not row.approved_version or (row.version != row.approved_version and not withdrawn(db,row) and not (scope and scope.version == row.version))):
        fail("PLAN_NOT_AMENDABLE", "请先核对当前已批准版本")
    if (blockers(acct, now_ms()) or acct.snapshot.get("reconcile_next_snapshot")
            or db.scalar(select(m.Command.id).where(m.Command.account_id == acct.id, m.Command.state.in_(ACTIVE)))):
        fail("RECONCILIATION_REQUIRED", "请等待券商回执及完整快照")
    revision = db.get(m.Revision, (row.id, row.approved_version))
    spec = PlanSpec.model_validate(revision.spec)
    if scope:
        from .touch import expand
        spec = expand(db, row, spec)
    if not (spec.external or spec.positions or spec.attached) and spec.schema_version != 2:
        fail("UNSUPPORTED_RULE", "旧入场计划请先转成交后管理")
    from .coordination import pending_risk
    if pending_risk(db,acct,row):
        fail("RECONCILIATION_REQUIRED","请先核实在途指令及活动挂单")
    items = []
    grants = list(db.scalars(select(m.Assignment).where(m.Assignment.account_id == acct.id,
            m.Assignment.plan_id == row.id, m.Assignment.ended_at.is_(None)).order_by(m.Assignment.position_id)))
    for grant in grants:
        if grant.version != row.approved_version:
            fail("MANAGEMENT_CONFLICT", "管理版本已变化")
        pos = db.get(m.Position, grant.position_id)
        order = verified_order(db, acct, pos)
        if Decimal(order.get("sl") or 0)<=0:
            fail("PROTECTION_CHANGED","请先核实券商止损")
        actions = prior_rules(db, acct, pos, grant, [g.position_id for g in grants])
        pending = {a["step_id"] for a in actions.values() if a["state"] != "completed"}
        items.append(dict(ticket=pos.ticket, position_id=pos.id, generation=grant.generation,
            symbol=order["symbol"], lots=order["lots"], sl=order["sl"], tp=order["tp"],
            identity=order_hash(order), rules=[dict(step_id=s.id, module=s.module or (
                "protection" if s.intent.action=="modify" else "exit"), **revisions.level_details(pos.anchor,s))
                for s in spec.steps if s.id in pending]))
    if not items:
        fail("MANAGEMENT_CONFLICT", "未找到仍在管理的持仓")
    check = dict(account_id=acct.id, plan_id=row.id, version=row.version, digest=revision.digest,
                 state=row.state, items=items, source_control=source_control(db, acct, row.id))
    return {**check, "review_digest":digest(check)}


def release_batch(db, acct, q):
    from .service import event, plan, plan_view

    check = release_review(db, acct, q)
    if any(check[k] != getattr(q,k) for k in ("version","digest","review_digest")):
        fail("REVIEW_CHANGED", "持仓或管理版本已变化，请重新审阅")
    row = plan(db, acct, q.plan_id)
    at = now_ms()
    for item in check["items"]:
        grant = db.get(m.Assignment, (acct.id,item["position_id"],item["generation"]))
        grant.ended_at = at
    row.state = "released"
    from .workflow_actions import advance_if_tracked
    advance_if_tracked(db, row)
    event(db, acct, "management_released", check, plan_id=row.id)
    db.flush()
    return plan_view(db, row)
