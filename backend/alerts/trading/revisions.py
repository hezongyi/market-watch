"""Review an immutable amendment against broker facts under the account lock."""
from decimal import Decimal

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms, uid
from . import models as m
from .domain import ACTIVE, blockers, digest, fail, order_hash
from .market_basis import level_quote
from .order_target import contract, managed_pending
from .position_watch import level_observation
from .schemas import PlanSpec


def signature(step):
    body = step.model_dump(exclude={"rule_id", "id", "priority"})
    if not step.condition.market:
        body["condition"].pop("market", None)
    if not step.condition.signal:
        body["condition"].pop("signal", None)
    elif not step.condition.signal.quality:
        body["condition"]["signal"].pop("quality", None)
    if step.condition.capture and step.intent.entry_policy == "candle_capture_v1":
        body["condition"]["capture"].pop("trigger", None)
        body["condition"]["capture"].pop("protect_fill", None)
    body["module"] = step.module or {"open": "entry", "modify": "protection",
                                     "close": "exit", "cancel": "entry"}[step.intent.action]
    for fields in [body["intent"], body["condition"]]:
        for key in ("threshold", "lots", "price", "sl", "tp", "max_spread", "max_deviation",
                    "max_loss_usd", "original_fraction"):
            if fields.get(key) is not None and "/" not in fields[key]:
                fields[key] = format(Decimal(fields[key]).normalize(), "f")
    return digest(body)


def logical_signature(step, aliases):
    """Rule semantics with dependency aliases resolved to stable rule identities."""
    body = step.model_dump(exclude={"rule_id", "id", "priority"})
    if not step.condition.market:
        body["condition"].pop("market", None)
    if not step.condition.signal:
        body["condition"].pop("signal", None)
    elif not step.condition.signal.quality:
        body["condition"]["signal"].pop("quality", None)
    if step.condition.capture and step.intent.entry_policy == "candle_capture_v1":
        body["condition"]["capture"].pop("trigger", None)
        body["condition"]["capture"].pop("protect_fill", None)
    body["module"] = step.module or {"open": "entry", "modify": "protection",
                                     "close": "exit", "cancel": "entry"}[step.intent.action]

    def ref(value):
        return aliases.get(value, value) if value else value

    if body.get("after"):
        body["after"] = ref(body["after"])
    if body.get("trigger"):
        body["trigger"] = ref(body["trigger"])
    if body.get("targets"):
        body["targets"] = [ref(value) for value in body["targets"]]
        if step.exit_scope:
            body["targets"].sort()
    if step.target_lots:
        body["target_lots"] = {ref(key): format(Decimal(value).normalize(), "f")
                               for key, value in step.target_lots.items()}
    if body["intent"].get("position_step"):
        body["intent"]["position_step"] = ref(body["intent"]["position_step"])
    for fields in [body["intent"], body["condition"]]:
        for key in ("threshold", "lots", "price", "sl", "tp", "max_spread", "max_deviation",
                    "max_loss_usd", "original_fraction"):
            if fields.get(key) is not None and "/" not in fields[key]:
                fields[key] = format(Decimal(fields[key]).normalize(), "f")
    return digest(body)


def identify(db, plan, body):
    from .handoff import inherited_ids, same_action
    spec = PlanSpec.model_validate(body)
    inherited = inherited_ids(db, plan, spec)
    known = {}
    all_known = set()
    revisions = list(db.scalars(select(m.Revision).where(m.Revision.plan_id == plan.id)
                                .order_by(m.Revision.version.desc())))
    for revision in revisions:
        if revision.spec.get("schema_version") == 2:
            steps = PlanSpec.model_validate(revision.spec).steps
            aliases = {**revision.spec.get("positions", {}), **{step.id: step.rule_id or step.id for step in steps}}
            for step in steps:
                rid = step.rule_id or step.id
                all_known.add(rid)
                known.setdefault(rid, logical_signature(step, aliases))
    inherited_ids_set = set(inherited.values())
    for step in spec.steps:
        if step.rule_id and step.rule_id not in all_known and step.rule_id not in inherited_ids_set:
            fail("UNKNOWN_RULE", "规则不属于当前计划")

    resolved = {}
    used = set()
    base_aliases = {
        step.id: (step.rule_id if step.rule_id and (
            step.rule_id in all_known or step.rule_id in inherited_ids_set) else step.id)
        for step in spec.steps
    }
    for _ in range(len(spec.steps) + 1):
        aliases = {**spec.positions, **{step.id: resolved.get(step.id, base_aliases[step.id]) for step in spec.steps}}
        progress = False
        for item, step in zip(body["steps"], spec.steps, strict=True):
            if step.id in resolved:
                continue
            prior = inherited.get((step.trigger or step.intent.position_step,
                same_action(step, for_management_rules=bool(spec.management_rules), positions=spec.positions))) if inherited else None
            key = logical_signature(step, aliases)
            want = step.rule_id if step.rule_id in known and known[step.rule_id] == key else None
            rid = prior or (want if want and want not in used else None)
            if not rid:
                rid = next((i for i, old in known.items() if old == key and i not in used), None)
            if rid and rid not in used:
                resolved[step.id] = rid
                used.add(rid)
                progress = True
        if not progress:
            break
    for item, step in zip(body["steps"], spec.steps, strict=True):
        rid = resolved.get(step.id)
        if not rid:
            rid = uid()
            resolved[step.id] = rid
            used.add(rid)
        item["rule_id"] = rid
    aliases = {**spec.positions, **{step.id: resolved[step.id] for step in spec.steps}}
    semantics = set()
    for step in spec.steps:
        key = logical_signature(step, aliases)
        if key in semantics:
            fail("DUPLICATE_RULE", "相同的规则只能出现一次")
        semantics.add(key)


def owner(db, acct, position_id):
    return db.scalar(select(m.Assignment).where(m.Assignment.account_id == acct.id,
        m.Assignment.position_id == position_id, m.Assignment.ended_at.is_(None)))


def inspect_position(db, acct, plan, candidate):
    from .order_positions import filled_order, remaining_position

    prior = db.get(m.Revision, (plan.id, plan.approved_version))
    original = PlanSpec.model_validate(prior.spec)
    entries = [s for s in original.steps if s.intent.action == "open"]
    if (len(entries) != 1 or entries[0].condition.capture or candidate.attached or candidate.positions
            or any(s.module == "add" or s.targets or s.trigger for s in candidate.steps)):
        fail("UNSUPPORTED_AMENDMENT", "当前修订只支持单笔已成交持仓")
    entry = entries[0]
    proposed = [s for s in candidate.steps if s.module == "entry"]
    if (len(proposed) != 1 or proposed[0].id != entry.id or signature(proposed[0]) != signature(entry)
            or candidate.max_account_risk_usd != original.max_account_risk_usd):
        fail("ENTRY_LOCKED", "已成交入场和账户风险限额已锁定")
    commands = list(db.scalars(select(m.Command).where(m.Command.plan_id == plan.id)))
    opened = [c for c in commands if c.payload["action"] == "open"]
    if managed_pending(entry):
        from .pending_entry import cancellation_matches
        runs = {r.command_id: r for r in db.scalars(select(m.RuleRun).where(
            m.RuleRun.account_id == acct.id, m.RuleRun.plan_id == plan.id,
            m.RuleRun.rule_id == entry.rule_id))}
        superseded = {runs[c.id].evidence.get("supersedes") for c in opened
                      if c.state == "succeeded" and c.id in runs}
        active = []
        for c in opened:
            if c.id not in runs or runs[c.id].evidence.get("capture_parent") != entry.id:
                fail("ENTRY_UNCONFIRMED", "入场指令来源不一致")
            if (c.id in superseded and c.generation is None and c.state == "expired"
                    and (c.result or {}).get("reason") == "SUPERSEDED_BEFORE_DISPATCH"):
                continue
            if c.state == "succeeded" and any(
                    x.state == "succeeded" and x.payload["action"] == "cancel"
                    and x.version == c.version and cancellation_matches(c, x) for x in commands):
                continue
            active.append(c)
        opened = active
    if len(opened) != 1 or (not managed_pending(entry) and opened[0].step_id != entry.id) or opened[0].state != "succeeded":
        fail("ENTRY_UNCONFIRMED", "需唯一且已核实的原始成交")
    source = opened[0]
    anchor = filled_order(db, acct, source)
    ticket, lots, related = remaining_position(db, plan.id, plan.approved_version, anchor, single_entry=True)
    order = next((o for o in acct.snapshot["orders"] if o["ticket"] == ticket), None)
    expected = anchor
    for cmd in related:
        result = cmd.result or {}
        if result.get("remaining_ticket") == ticket:
            expected = result["remaining_order"]
        if cmd.payload["action"] == "modify" and cmd.payload["ticket"] == ticket:
            expected = result["order"]
    if (not order or order_hash(order) != order_hash(expected) or Decimal(order["lots"]) != lots
            or Decimal(order["sl"]) <= 0 or order["status"] != "position"
            or order.get("broker_time") != expected.get("broker_time")):
        fail("POSITION_CHANGED", "余仓或保护与原始成交链不符，请先核对")
    from .positions import require_unclaimed
    require_unclaimed(db,acct,ticket,plan.id)
    pos = db.scalar(select(m.Position).where(m.Position.account_id == acct.id, m.Position.origin_key == source.id))
    if managed_pending(entry) and not pos:
        fail("ENTRY_UNCONFIRMED", "尚未确认实际入场持仓")
    if not pos and db.scalar(select(m.Position.id).where(m.Position.account_id==acct.id,
            m.Position.ticket==ticket,m.Position.status!="closed")):
        fail("MANAGEMENT_CONFLICT","此持仓已有交易组，请核对管理权")
    grant = owner(db, acct, pos.id) if pos else None
    if pos and (pos.status != "open" or pos.ticket != ticket or Decimal(pos.remaining_lots) != lots
                or not grant or grant.plan_id != plan.id or grant.version != plan.approved_version):
        fail("MANAGEMENT_CONFLICT", "此持仓的管理权已变更")
    for other in db.scalars(select(m.Plan).where(m.Plan.account_id == acct.id, m.Plan.id != plan.id,
                            m.Plan.state.in_(["approved", "active", "paused_entries", "expiring"]))):
        rev = db.get(m.Revision, (other.id, other.approved_version))
        if rev and (rev.spec.get("attached") or {}).get("ticket") == ticket:
            fail("MANAGEMENT_CONFLICT", "持仓已被其他计划托管")
    return source, anchor, order, pos, grant


def completed_legacy(db, source, candidate):
    """An old step may be renamed, but one receipt must map to exactly one rule."""
    revision = db.get(m.Revision, (source.plan_id, source.version))
    if revision.spec.get("schema_version") == 2:
        return {}
    legacy = {step.id: step for step in PlanSpec.model_validate(revision.spec).steps}
    rules = {signature(step): step for step in candidate.steps}
    completed = {}
    for cmd in db.scalars(select(m.Command).where(m.Command.plan_id == source.plan_id,
                          m.Command.version == source.version, m.Command.id != source.id)):
        original = legacy.get(cmd.step_id)
        step = original and rules.get(signature(original))
        if (cmd.state != "succeeded" or not step or step.id in completed
                or original.intent.position_step != source.step_id):
            fail("LEGACY_ACTION_REVIEW", "已执行的旧规则需原样保留，无法唯一匹配时请核对回执")
        completed[step.id] = cmd
    return completed


def check_action(acct, at, anchor, order, step, remaining, completed, check, result, *, db=None, position_id=None, defer_levels=False):
    from . import managed_exit
    rule = contract(acct, step.intent)
    preserve = False
    broker_tp = step.intent.action == "modify" and step.intent.tp is not None
    if step.condition.kind == "boundary_v1" and step.intent.action=="modify":
        from .boundaries import require
        require(db,acct,step)
        boundary = step.condition.managed_exit.boundary
        if boundary.stop == "lock":
            from .protection import stop_price
            from .schemas import StopProtection
            stop_price(StopProtection(mode="lock",start="r",lock_r=boundary.target),anchor,order,rule)
        check.update(state="waiting", stop=order["sl"], current_tp=order["tp"])
        return remaining
    if step.condition.kind == "protection_v1":
        from .protection import review
        review(db, acct, step, anchor, order, rule, at, check, position_id=position_id)
        return remaining
    if step.condition.kind == "trail_after_r":
        stop = anchor.get("risk_sl", anchor["sl"])
        if not stop or (Decimal(anchor["open_price"]) - Decimal(stop)) * (1 if order["order_type"] == "buy" else -1) <= 0:
            fail("ORIGINAL_R_UNKNOWN", "移动保护需要已核实的初始风险")
        managed_exit.candles(db, step.condition.managed_exit.candle, step.intent.symbol, at, 1)
        check.update(state="waiting", stop=order["sl"], current_tp=order["tp"])
        return remaining
    if broker_tp:
        from .domain import check_intent

        check.update(tp=step.intent.tp, current_tp=order["tp"], lots=order["lots"], stop=order["sl"])
        preserve = Decimal(order["tp"]) == Decimal(step.intent.tp)
        if not preserve:
            payload = step.intent.model_dump(exclude_unset=True, exclude={"position_step"})
            payload.update(ticket=order["ticket"], expected_order_hash=order_hash(order))
            check_intent(acct, payload, at, risk_limit=result["summary"]["max_account_risk_usd"])
    elif step.module == "protection":
        stop = step.intent.sl or anchor["open_price"]
        check["stop"] = stop
        if Decimal(stop) % Decimal(rule["tick_size"]):
            fail("PRICE_STEP", "保护价不符合报价精度")
        direction = 1 if order["order_type"] == "buy" else -1
        preserve = direction * (Decimal(stop) - Decimal(order["sl"])) <= 0
    if step.module == "exit":
        predecessor = next((s for s in result["summary"]["steps"] if s["id"] == step.after), None)
        prior_intent = predecessor["intent"] if predecessor else {}
        clear_predecessor = (prior_intent.get("action") == "modify" and prior_intent.get("tp") is not None
                             and Decimal(prior_intent["tp"]) == 0
                             and prior_intent.get("position_step") == step.intent.position_step)
        managed_exit.check_existing_tp(step, order, clear_predecessor=clear_predecessor)
        if clear_predecessor and Decimal(order["tp"]) > 0:
            check["requires_broker_tp_clear"] = step.after
        from .exits import fractional_lots
        intent = step.intent
        if intent.original_fraction:
            amount = fractional_lots(Decimal(anchor["lots"]), remaining, intent, rule)
        else:
            amount = remaining if intent.close_remaining else Decimal(intent.lots)
        remaining -= amount
        minimum = Decimal(rule["lot_min"])
        if (amount < minimum or amount % Decimal(rule["lot_step"]) or remaining < 0
                or (remaining and remaining < minimum)):
            fail("SHARE_UNEXECUTABLE", "平仓数量超出有效余量")
        check.update(lots=str(amount), remaining_lots=str(remaining), original_lots=anchor["lots"],
                     entry=anchor["open_price"], stop=order["sl"], current_tp=order["tp"])
    quote = acct.snapshot["quotes"].get(order["symbol"])
    # A resting condition can be approved without treating the last tick as a hit.
    conditional = (defer_levels and acct.identity["environment"] == "demo"
                   and step.module in {"exit", "protection"} and not step.exit_window_seconds
                   and step.condition.kind in {"at_or_above", "at_or_below"}
                   and step.condition.source in {"mt4_r_v1", "mt4_exit_v1"})
    if conditional and step.condition.source == "mt4_r_v1":
        stop = anchor.get("risk_sl", anchor.get("sl"))
        direction = 1 if anchor["order_type"] == "buy" else -1
        if not stop or direction * (Decimal(anchor["open_price"]) - Decimal(stop)) <= 0:
            fail("ORIGINAL_R_UNKNOWN", "无法确定初始风险距离")
    try:
        if conditional:
            from .entry_session import management_wait
            if management_wait(acct, step, at):
                fail("QUOTE_STALE", "等待可交易行情")
        if not quote or not 0 <= at - quote["observed_at"] <= 15000:
            fail("QUOTE_STALE", "等待最新报价")
        if step.condition.managed_exit:
            evidence = managed_exit.evaluate(db, acct, step, anchor, at)
            if evidence:
                check["trigger_evidence"] = evidence
            hit = bool(evidence and not evidence.get("consume"))
        else:
            hit = broker_tp or level_observation(anchor, level_quote(db, acct, step, quote, at), step.condition)
    except CapabilityError as error:
        if not conditional or error.code != "QUOTE_STALE":
            raise
        check["state"] = "waiting"
        result.setdefault("deferred_levels", []).append(step.id)
        return remaining
    check["state"] = "waiting"
    if hit and (not step.after or step.after in completed):
        if preserve:
            check["state"] = "preserved"
            completed.add(step.id)
            return remaining
        result["immediate"].append(step.id)
        check["state"] = "immediate"
    return remaining


def review(db, acct, plan):
    from .managed_exit import supported
    revision = db.get(m.Revision, (plan.id, plan.version))
    candidate = PlanSpec.model_validate(revision.spec)
    at = now_ms()
    issues = list(blockers(acct, at))
    result = dict(plan_id=plan.id, version=plan.version, approved_version=plan.approved_version,
                  digest=revision.digest, state=plan.state, issues=issues, steps=[], immediate=[],
                  summary=revision.spec)
    from .portions import queue_review
    result.update(queue_review(candidate))
    if marker:=db.get(m.PlanControl,plan.id):
        result["control_seq"]=marker.sequence
    if not candidate.steps:
        result["issues"] = ["ENTRY_DRAFT_INCOMPLETE" if candidate.entry_draft_v1 else "HOLDINGS_REQUIRED"]
        return result
    if (candidate.steps[0].condition.signal or candidate.steps[0].condition.capture) and not plan.approved_version:
        result["issues"] = ["SIGNAL_REQUIRES_PREPARATION"]
        return result
    if candidate.split_entry:
        result["issues"] = ["SPLIT_ENTRY_REQUIRES_PREPARATION"]
        return result
    from .entry_preparation import check_stop_account, rule_format
    try:
        from .managed_exit import verify_plan_trends
        check_stop_account(acct, candidate)
        verify_plan_trends(db, acct, candidate, at)
        if rule_format(candidate) == 11 and not plan.approved_version:
            from .pending_capabilities import require_admission
            require_admission(acct, candidate.steps[0])
        if minimum := rule_format(candidate):
            from .workflow_actions import require_capability
            require_capability(db, minimum=minimum)
    except CapabilityError as err:
        issues.append(err.code)
        return result
    if candidate.external or candidate.positions:
        from .handoff import review_batch
        return review_batch(db, acct, plan, candidate, at, result)
    if not plan.approved_version and plan.state=="draft":
        from . import initial
        return initial.review(db,acct,candidate,at,result)
    if not plan.approved_version or plan.state not in {"approved", "active", "paused_entries", "expired"}:
        issues.append("PLAN_NOT_AMENDABLE")
        return result
    if (revision.spec.get("opening_policy_v3") or revision.spec.get("opening_policy_v2")) is not None:
        fail("OPENING_POLICY", "开市策略须经过首次审批，不能作为修订直接应用")
    if plan.approved_version == plan.version:
        issues.append("PLAN_NOT_AMENDABLE")
        return result
    if db.scalar(select(m.Command.id).where(m.Command.account_id == acct.id, m.Command.state.in_(ACTIVE))):
        issues.append("RECONCILIATION_REQUIRED")
    if candidate.management_due(at):
        issues.append("PLAN_EXPIRED")
    try:
        source, anchor, order, pos, grant = inspect_position(db, acct, plan, candidate)
        if acct.snapshot.get("reconcile_next_snapshot"):
            fail("RECONCILIATION_REQUIRED", "等待券商快照确认")
        result.update(origin=source.id, ticket=order["ticket"], order_hash=order_hash(order),
                      generation=grant.generation if grant else 0, position_id=pos.id if pos else None,
                      lots=order["lots"], entry=anchor["open_price"], current_sl=order["sl"], initial_sl=anchor["sl"])
        prior = db.get(m.Revision, (plan.id, plan.approved_version))
        prior_spec = PlanSpec.model_validate(prior.spec)
        prior_aliases = {st.id: st.rule_id or st.id for st in prior_spec.steps}
        candidate_aliases = {st.id: st.rule_id or st.id for st in candidate.steps}
        before = {logical_signature(st, prior_aliases): st.id for st in prior_spec.steps}
        after = {logical_signature(st, candidate_aliases) for st in candidate.steps}
        result["removed"] = [name for key, name in before.items() if key not in after]
        inherited = completed_legacy(db, source, candidate)
        entry_alias = next(st.id for st in candidate.steps if st.module == "entry")
        completed = {entry_alias}
        remaining = Decimal(order["lots"])
        for step in candidate.steps:
            check = dict(step_id=step.id, rule_id=step.rule_id, module=step.module)
            check["change"] = "kept" if logical_signature(step, candidate_aliases) in before else "added"
            result["steps"].append(check)
            if step.module == "entry":
                check.update(state="filled", command_id=source.id)
                continue
            broker_tp = step.module == "protection" and step.intent.action == "modify" and step.intent.tp is not None and step.condition.kind == "immediate"
            if (step.intent.position_step != entry_alias or
                    not supported(step)
                    or step.module not in {"exit","protection"}):
                fail("UNSUPPORTED_RULE", "仅支持已成交订单的价位或 R 条件保护和平仓")
            if not broker_tp:
                check.update(level_details(anchor, step))
            else:
                check.update(label="券商止盈", tp=step.intent.tp, current_tp=order["tp"], lots=order["lots"])
            from .protection import settled_once
            if outcome := settled_once(db, acct, step, pos.id if pos else None):
                if outcome["state"] != "completed":
                    fail("RULE_CONSUMED", "原一次保护已拒绝或过期，请移除或重新设置条件")
                completed.add(step.id)
                check.update(**outcome)
                continue
            run = db.scalar(select(m.RuleRun).where(m.RuleRun.account_id == acct.id,
                m.RuleRun.rule_id == step.rule_id, m.RuleRun.plan_id == plan.id))
            if run or step.id in inherited:
                cmd = db.get(m.Command, run.command_id) if run else inherited[step.id]
                if cmd.state != "succeeded":
                    fail("RESULT_UNCONFIRMED", "请先核实旧指令")
                completed.add(step.id)
                check.update(state="completed", command_id=cmd.id)
                if step.module == "exit":
                    check["lots"] = cmd.payload["lots"]
                continue
            if step.portions:
                from .portions import quantities
                amounts = quantities(remaining, step.portions, contract(acct,step.intent))
                check.update(state="waiting", lots=str(amounts[0]), schedule=[str(v) for v in amounts])
                continue
            remaining = check_action(acct, at, anchor, order, step, remaining, completed, check, result,
                                     db=db, position_id=pos.id if pos else None, defer_levels=True)
    except CapabilityError as err:
        issues.append(err.code)
        return result
    result["review_digest"] = digest(result)
    return result


def apply(db, acct, plan, q):
    from .service import event, plan_view

    revision = db.get(m.Revision, (plan.id, plan.version))
    if (plan.version != q.version or (plan.approved_version or 0) != q.approved_version
            or revision.digest != q.digest or revision.spec.get("schema_version") != 2):
        fail("VERSION_CONFLICT", "计划版本已变更，请重新审阅")
    if revision.approved_at or plan.approved_version == plan.version:
        fail("PLAN_NOT_AMENDABLE", "当前版本已经生效，请保存新草稿后再应用")
    from .entry_preparation import require_single_entry
    require_single_entry(PlanSpec.model_validate(revision.spec))
    from .watch_policy import admit_revision
    previous = (PlanSpec.model_validate(db.get(m.Revision, (plan.id, plan.approved_version)).spec)
                if plan.approved_version else None)
    admit_revision(db, acct, plan, PlanSpec.model_validate(revision.spec), previous)
    if revision.spec.get("management_end")=="until_flat":
        from .workflow_actions import require_capability
        require_capability(db)
    check = review(db, acct, plan)
    if check["issues"] or check.get("review_digest") != q.review_digest:
        fail("REVIEW_CHANGED", "请重新预览 " + ", ".join(check["issues"] or ["即时执行条件或持仓已变化"]))
    from .references import check_approval
    check_approval(db, revision.spec)
    spec = PlanSpec.model_validate(revision.spec)
    from .entry_preparation import check_stop_account, rule_format
    check_stop_account(acct,spec)
    if minimum := rule_format(spec):
        from .workflow_actions import require_format
        require_format(db, minimum)
    if spec.external or spec.positions:
        from .handoff import accept_batch
        return accept_batch(db, acct, plan, revision, check)
    if not plan.approved_version:
        if not q.confirm_entry:
            fail("REVIEW_REQUIRED","请在手机审阅并明确确认立即入场")
        from .initial import activate
        return activate(db,acct,plan,revision,spec,check)
    source, anchor, order, pos, grant = inspect_position(db, acct, plan, spec)
    at = now_ms()
    if not pos:
        group = m.TradingGroup(account_id=acct.id, symbol=order["symbol"], direction=order["order_type"])
        db.add(group)
        db.flush()
        pos = m.Position(account_id=acct.id, source_plan_id=plan.id, group_id=group.id,
                         origin_key=source.id, anchor=anchor, ticket=order["ticket"], remaining_lots=order["lots"])
        db.add(pos)
        db.flush()
        db.add(m.Assignment(account_id=acct.id, position_id=pos.id, plan_id=plan.id, version=source.version,
                            generation=1, started_at=source.updated_at, ended_at=at))
        from .positions import restore_legs
        restore_legs(db,acct,source,pos)
        generation = 2
    else:
        grant.ended_at = at
        generation = grant.generation + 1
    db.flush()
    db.add(m.Assignment(account_id=acct.id, position_id=pos.id, plan_id=plan.id, version=plan.version,
                        generation=generation, started_at=at))
    db.flush()
    for item in check["steps"]:
        if item["state"] == "preserved" or (item["state"] == "completed" and not item.get("command_id")):
            db.add(m.ConditionState(plan_id=plan.id, version=plan.version, step_id=item["step_id"],
                evidence={"consumed": True, "confirmed": True, "reason": "ALREADY_PROTECTED", "stop": order["sl"]}))
        if not item.get("command_id"):
            continue
        evidence = dict(consumed=True, confirmed=True, command_id=item["command_id"])
        if item["module"] == "entry":
            evidence.update(anchor=anchor, portion_basis=pos.remaining_lots, filled=True, position_id=pos.id, ticket=order["ticket"])
        db.add(m.ConditionState(plan_id=plan.id, version=plan.version, step_id=item["step_id"], evidence=evidence))
        run = db.scalar(select(m.RuleRun).where(m.RuleRun.command_id == item["command_id"]))
        if run:
            run.version = plan.version
        else:
            db.add(m.RuleRun(account_id=acct.id, plan_id=plan.id, rule_id=item["rule_id"],
                target_id=pos.group_id if item["module"] == "entry" else pos.id,
                position_id=pos.id, generation=1, original_version=source.version,
                version=plan.version, command_id=item["command_id"], evidence=evidence))
    from .protection import inherit_progress
    inherit_progress(db, plan, spec, (plan.id, plan.approved_version))
    revision.approved_at = at
    plan.approved_version = plan.version
    from .workflow_actions import advance_if_tracked
    advance_if_tracked(db, plan)
    if plan.state != "paused_entries":
        plan.state = "active"
    db.flush()
    event(db, acct, "plan_applied", {**check, "generation": generation, "position_id": pos.id}, plan_id=plan.id)
    return plan_view(db, plan)


def bind_run(db, acct, plan, step, cmd, evidence):
    if step.module=="entry":
        ordinal = 1
        if step.condition.capture or managed_pending(step) or evidence.get("touch_part"):
            from sqlalchemy import func
            ordinal += db.scalar(select(func.max(m.RuleRun.ordinal)).where(m.RuleRun.account_id == acct.id,
                m.RuleRun.rule_id == step.rule_id, m.RuleRun.target_id == plan.id)) or 0
            evidence = {**evidence, "capture_parent": step.id}
        return m.RuleRun(ordinal=ordinal,account_id=acct.id,plan_id=plan.id,rule_id=step.rule_id,command_id=cmd.id,
            target_id=plan.id,evidence=evidence,original_version=cmd.version,version=cmd.version)
    alias = step.trigger if step.module == "add" else step.intent.position_step
    anchor = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
    position_id = anchor.evidence.get("position_id") if anchor else None
    grant = owner(db, acct, position_id)
    if step.condition.scale and cmd.payload["action"]=="cancel" and evidence.get("scale"):
        state=db.get(m.ConditionState,(plan.id,cmd.version,step.id))
        opening=db.get(m.Command,state.evidence["opening"])
        source=db.scalar(select(m.RuleRun).where(m.RuleRun.command_id==opening.id,m.RuleRun.account_id==acct.id))
        if (not source or source.plan_id!=plan.id or source.version!=cmd.version or source.position_id!=position_id
                or source.rule_id!=step.rule_id or opening.result["order"]["ticket"]!=cmd.payload["ticket"]):
            fail("MANAGEMENT_CONFLICT","未核实可撤销的原加仓单")
        grant=source
    elif not grant or grant.plan_id != plan.id or grant.version != plan.approved_version:
        fail("MANAGEMENT_CONFLICT", "持仓管理权限已变更")
    target_id = db.get(m.Position,position_id).group_id if step.module == "add" else position_id
    prior = db.scalar(select(m.RuleRun).where(m.RuleRun.account_id == acct.id,
            m.RuleRun.rule_id == step.rule_id, m.RuleRun.target_id == target_id)
            .order_by(m.RuleRun.ordinal.desc()).limit(1))
    if prior and not (step.condition.scale and evidence.get('scale')) and not (step.portions and prior.command_id == evidence.get("retry_of")
                      and prior.plan_id == plan.id and prior.version == plan.approved_version
                      and db.get(m.Command, prior.command_id).state in {"rejected","expired"}):
        fail("RULE_CONSUMED", "该规则已执行")
    return m.RuleRun(ordinal=prior.ordinal+1 if prior else 1, account_id=acct.id, plan_id=plan.id, rule_id=step.rule_id, command_id=cmd.id,
        target_id=target_id, position_id=position_id, generation=grant.generation, evidence=evidence,
        original_version=cmd.version, version=cmd.version)


def verify_run(db, acct, cmd):
    run = db.scalar(select(m.RuleRun).where(m.RuleRun.account_id == acct.id, m.RuleRun.command_id == cmd.id))
    if run is None:
        if cmd.payload.get("action") == "cancel" and cmd.step_id in {"entry-cancel", "entry-cancel-remainder"}:
            revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
            if revision:
                spec = PlanSpec.model_validate(revision.spec)
                if cmd.step_id == "entry-cancel-remainder" and not spec.split_entry:
                    fail("MANAGEMENT_CONFLICT", "没有获批的拆票余量")
                opening = spec.steps[int(cmd.step_id == "entry-cancel-remainder")]
                from .order_target import entry_command
                entry = entry_command(db,cmd.plan_id,cmd.version,opening.id)
                if (entry and entry.state == "succeeded"
                        and ((entry.result or {}).get("order") or {}).get("ticket") == cmd.payload.get("ticket")):
                    return
        fail("MANAGEMENT_CONFLICT", "该指令没有对应的已批准规则")
    if run.evidence.get("touch_part"):
        from .touch_execution import verify
        verify(db,acct,cmd,run)
        return
    if run.evidence.get("scale"):
        from .scale_engine import verify
        verify(db,acct,cmd,run)
        if cmd.payload["action"]=="cancel":
            return
    if reviewed := run.evidence.get("review_price"):
        order = next((o for o in acct.snapshot["orders"] if o["ticket"]==cmd.payload["ticket"]), None)
        quote = acct.snapshot.get("quotes",{}).get(cmd.payload["symbol"],{})
        value = quote.get("bid" if order and order["order_type"]=="buy" else "ask")
        if not order or not value or abs(Decimal(value)-Decimal(reviewed)) > Decimal(cmd.payload["max_deviation"]):
            fail("DEVIATION_LIMIT", "补执行价格超出批准偏离")
    if (run and not run.position_id and run.target_id==cmd.plan_id and run.plan_id==cmd.plan_id
            and run.version==cmd.version and cmd.payload["action"]=="open"):
        return
    if parent := run.evidence.get("capture_parent"):
        state = db.get(m.ConditionState, (cmd.plan_id, cmd.version, parent))
        if (not state or run.plan_id != cmd.plan_id or run.version != cmd.version
                or state.evidence.get("ticket") != cmd.payload.get("ticket")):
            fail("MANAGEMENT_CONFLICT", "回撤指令与当前托管单不一致")
        if state.evidence.get("position_id"):
            grant = owner(db, acct, state.evidence["position_id"])
            if not grant or grant.plan_id != cmd.plan_id or grant.version != cmd.version:
                fail("MANAGEMENT_CONFLICT", "持仓已转交")
        return
    grant = owner(db, acct, run.position_id) if run else None
    if not grant or grant.generation != run.generation or grant.plan_id != cmd.plan_id or grant.version != cmd.version:
        fail("MANAGEMENT_CONFLICT", "该指令的持仓授权已经失效")
    if cmd.payload.get("ticket") and not run.evidence.get("scale"):
        from .handoff import verified_order
        if verified_order(db,acct,db.get(m.Position,run.position_id))["ticket"]!=cmd.payload["ticket"]:
            fail("POSITION_CHANGED","指令目标已变更")

def r_level(anchor, multiple):
    entry = Decimal(anchor["open_price"])
    return entry + multiple * (entry - Decimal(anchor.get("risk_sl", anchor["sl"])))


def level_details(anchor, step):
    buy = anchor["order_type"] == "buy"
    if step.condition.managed_exit:
        return {"side": "Bid" if buy else "Ask", "trigger_kind": step.condition.kind,
                "exit_condition": step.condition.managed_exit.model_dump(exclude_none=True),
                "level": step.condition.threshold}
    if step.intent.tp is not None and step.condition.kind == "immediate":
        return {"side": "Bid" if buy else "Ask", "trigger_kind": "broker_tp", "level": step.intent.tp}
    target = Decimal(step.condition.threshold)
    in_r = step.condition.source == "mt4_r_v1"
    if in_r:
        target = r_level(anchor, target)
    above = (step.condition.kind == "at_or_above") == (buy or not in_r)
    return {"side": "Bid" if buy else "Ask", "comparison": "≥" if above else "≤", "level": format(target, "f")}


def rule_details(plan, spec, commands, conditions, owned, snapshot, review, closed=frozenset(), *, expanded=None):
    from .domain import FRESH_MS
    from .exits import fractional_lots
    from .managed_exit import supported

    at = now_ms()
    current = {c.step_id: c for c in commands if c.version == plan.approved_version}
    by_id = {c.id: c for c in commands}
    evidence = {c.step_id: c.evidence for c in conditions}
    positions = {p.id:p for p in owned}
    orders = {o["ticket"]:o for o in review["orders"]}
    rows = []
    for step in (expanded or PlanSpec.model_validate(spec)).steps:
        if step.module not in {"exit", "protection","add"} or not supported(step):
            continue
        alias = step.trigger or step.intent.position_step
        binding = evidence.get(alias,{})
        if binding.get("transferred_to") or not binding.get("anchor"):
            continue
        flat = all(evidence.get(key, {}).get("position_id") in closed for key in (step.targets or [alias]))
        reference = binding["anchor"]
        pos = positions.get(binding.get("position_id"))
        ticket = pos.ticket if pos else None
        order = orders.get(ticket)
        cmd = current.get(step.id)
        fact = evidence.get(step.id,{})
        state = cmd.state if cmd else "completed" if fact.get("consumed") else "waiting"
        if fact.get("exit_triggered") and fact.get("targets"):
            state = "interrupted" if plan.state=="stopped" else "executing"
        if state=="waiting":
            if not order or not review["complete"]:
                state="unverified"
            elif step.module=="add" and at >= (spec.get("add_deadline") or spec["expires_at"]):
                state="expired"
            elif plan.state=="stopped" or (step.module=="add" and plan.state=="paused_entries"):
                state="paused"
            elif step.id not in review["next_steps"]:
                state="deferred"
        if step.module == "protection":
            if step.condition.kind == "protection_v1":
                policy = step.condition.managed_exit.protection
                label = {"lock": f"锁定盈利 {policy.lock_r}R", "cost": "覆盖已知成本",
                         "candle": "K 线保护", "distance": f"跟踪价差 {policy.distance}"}[policy.mode]
            elif step.condition.kind == "trail_after_r":
                label = "移动保护"
            elif step.intent.tp is not None:
                label = "清除券商止盈" if not Decimal(step.intent.tp) else "设置券商止盈"
                if (cmd and cmd.state == "succeeded") or fact.get("confirmed"):
                    confirmed = not cmd or (cmd.result or {}).get("snapshot_confirmed_at")
                    live_target = (order and review["complete"] and not snapshot.get("reconcile_next_snapshot")
                                   and Decimal(order["tp"]) == Decimal(step.intent.tp))
                    state = "completed" if confirmed and (live_target or (not order and plan.state == "completed")) else "unverified"
            else:
                label = f"收紧至 {step.intent.sl}" if step.intent.sl else "保本"
        elif step.module == "add":
            label = "同向加仓"
        else:
            label = ("整组" if step.targets else "")+("平余仓" if step.intent.close_remaining else "减仓")
        fields = level_details(reference,step)
        if step.exit_offset:
            fields["exit_offset"] = step.exit_offset.model_dump()
        if step.exit_window_seconds:
            fields["exit_window_seconds"] = step.exit_window_seconds
            hit = fact.get("exit_signal") or fact.get("trigger") or (fact.get("portion") or {}).get("trigger")
            if hit:
                fields["exit_signal"] = hit
            if fact.get("drawdown"):
                fields["drawdown"] = fact["drawdown"]
            if fact.get("reason") == "REFERENCE_CLOSED" or fact.get("window_missed") or fact.get("exit_interrupted"):
                state = "interrupted"
            elif fact.get("reason") == "TIME_R_NOT_MET":
                state = "skipped"
            elif fact.get("exit_signal") and not fact.get("consumed") and not fact.get("exit_triggered"):
                state = "queued"
        if step.condition.kind == "boundary_v1":
            policy = step.condition.managed_exit.boundary
            fields["boundary"] = fact.get("boundary",{})
            label = {"trend":"趋势线", "price":"收盘价","sma9_v1":"SMA9"}[policy.basis] + (
                "收紧止损" if policy.stop else label)
        if step.portions:
            label = f"平 1 份 · 共 {step.portions} 份"
            if part := fact.get("portion"):
                from .portions import progress
                fields["portion"] = {**part, "progress": progress(part, fact.get("targets", []), by_id)}
                label = f"第 {part['number']}/{part['count']} 份"
                if not fact.get("consumed"):
                    state = "executing" if fact.get("targets") else "queued"
            elif flat and state == "unverified" and not fact.get("exit_triggered") and not cmd:
                state = "skipped"
            if fact.get("portion_blocked"):
                state = "interrupted"
        if step.defensive:
            fields["defensive"] = True
        if fact.get("trail"):
            trail = dict(fact["trail"])
            modification = by_id.get(trail.get("command_id"))
            if modification:
                trail["state"] = modification.state
                if modification.state == "accepted" and (modification.result or {}).get("waiting_guard"):
                    trail.update(state="waiting", reason=modification.result["waiting_guard"])
                if modification.state == "succeeded":
                    result = modification.result or {}
                    broker = result.get("order")
                    same_position = trail.get("position_id") == binding.get("position_id") and bool(binding.get("position_id"))
                    verified = (same_position and result.get("snapshot_confirmed_at") and broker
                                and trail.get("stop") and Decimal(broker["sl"]) == Decimal(trail["stop"]))
                    live = (order and broker and review["complete"] and not snapshot.get("reconcile_next_snapshot")
                            and (order_hash(order) == order_hash(broker) or
                                 (verified and Decimal(order["sl"]) > 0 and
                                  (Decimal(order["sl"]) - Decimal(broker["sl"])) *
                                  (1 if reference["order_type"] == "buy" else -1) >= 0)))
                    trail["state"] = "confirmed" if live or (flat and verified) else "unverified"
                    if flat and verified:
                        state = "completed"
            if trail["state"] in {"rejected", "expired", "unknown", "unverified"}:
                state = trail["state"]
            trigger = step.condition.managed_exit
            if (trigger and trigger.protection and trigger.protection.once_at
                    and trail["state"] in {"confirmed","preserved"}):
                state = "completed"
            fields["trail"] = trail
        if fact.get("targets"):
            fields["targets"] = fact["targets"]
        if step.intent.lots and step.module == "exit":
            fields["close_lots"] = step.intent.lots
        if step.intent.tp is not None and order:
            fields["current_tp"] = order["tp"]
        rule = next((r for r in snapshot.get("instruments",[]) if r["symbol"]==step.intent.symbol
                     and r["version"]==step.intent.rule_version),None)
        if rule:
            fields["price_places"] = max(0,-Decimal(rule["tick_size"]).normalize().as_tuple().exponent)
            if order and state=="waiting" and step.intent.original_fraction and not step.targets:
                try:
                    fields["close_lots"] = format(fractional_lots(Decimal(reference["lots"]),
                        Decimal(order["lots"]),step.intent,rule),"f")
                except CapabilityError as err:
                    state="unverified"
                    fields["quantity_issue"]=err.code
        quote = (fact.get("exit_sample") if step.exit_window_seconds else
                 (snapshot.get("quotes") or {}).get(step.intent.symbol))
        if quote and quote.get(fields["side"].lower()) and 0 <= at-quote["observed_at"] <= FRESH_MS and order:
            value=quote[fields["side"].lower()]
            fields.update(quote=value,observed_at=quote["observed_at"])
            stop=reference.get("risk_sl",reference["sl"])
            distance=Decimal(reference["open_price"])-Decimal(stop or reference["open_price"])
            if distance and stop and (distance>0)==(reference["order_type"]=="buy"):
                fields["progress_r"]=format((Decimal(value)-Decimal(reference["open_price"]))/distance,"f")
        elif state=="waiting":
            state="stale"
        rows.append(dict(step_id=step.id, rule_id=step.rule_id, state=state, label=label,
                         ticket=ticket,position_id=binding.get("position_id"),module=step.module,
                         reason=(fact.get("reason") or "POSITION_CLOSED" if state == "skipped" else
                                 None if flat and state == "completed" else
                                 fact.get("reason") or fact.get("waiting_reason")),entry=reference["open_price"],
                         initial_sl=reference.get("risk_sl",reference["sl"]),
                         command_id=cmd.id if cmd else fact.get("command_id"), **fields))
    return rows
