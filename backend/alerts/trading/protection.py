"""Versioned protective stop decisions. Execution remains with the managed order pipeline."""
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from itertools import islice
from types import SimpleNamespace

from sqlalchemy import select

from . import managed_exit as exits
from . import models as m
from .domain import digest, fail
from .market_basis import level_quote
from .position_watch import level_observation
from .schemas import Condition


def side(anchor):
    return 1 if anchor["order_type"] == "buy" else -1


def stop_price(policy, anchor, order, rule, *, bar=None, atr=None, extreme=None):
    sign = side(anchor)
    tick = Decimal(rule["tick_size"])
    entry = Decimal(anchor["open_price"])
    if policy.mode == "lock":
        if anchor.get("risk_basis") == "unknown" or not anchor.get("risk_sl", anchor.get("sl")):
            fail("ORIGINAL_R_UNKNOWN", "锁盈需要已核实的原始止损")
        risk = sign * (entry - Decimal(anchor.get("risk_sl") or anchor["sl"] or "0"))
        if risk <= 0 or entry - sign * risk <= 0:
            fail("ORIGINAL_R_UNKNOWN", "锁盈需要原始风险")
        raw = entry + sign * risk * Decimal(policy.lock_r)
    elif policy.mode == "cost":
        value = Decimal(rule["tick_value"]) * Decimal(order["lots"])
        if (not {"commission", "swap"} <= order.keys() or value <= 0
                or Decimal(anchor["lots"]) != Decimal(order["lots"])):
            fail("COST_UNKNOWN", "当前余仓费用无法核实")
        spent = max(Decimal(0), -Decimal(order["commission"]) - Decimal(order["swap"]))
        raw = entry + sign * tick * (spent / value).to_integral_value(rounding=ROUND_CEILING)
    elif policy.mode == "distance":
        distance = Decimal(policy.distance)
        if distance % tick:
            fail("PRICE_STEP", "跟踪距离不符合合约精度")
        raw = extreme - sign * distance
    else:
        if "high" in bar and "low" in bar:
            from .candle_stop import level
            return Decimal(level(bar,anchor["order_type"],tick,policy.atr or "0",atr))
        raw = Decimal(str(bar["low" if sign == 1 else "high"]))
        if policy.atr:
            if atr is None or Decimal(atr) <= 0:
                fail("ANALYSIS_INPUT_PENDING", "等待参考柱 ATR14")
            raw -= sign * Decimal(atr) * Decimal(policy.atr)
    return tick * (raw / tick).to_integral_value(rounding=ROUND_FLOOR if sign == 1 else ROUND_CEILING)


def activation(policy, anchor, quote, threshold):
    key = "bid" if side(anchor) == 1 else "ask"
    if not quote.get(key):
        fail("QUOTE_STALE", "等待获批行情侧")
    if policy.start == "immediate":
        return True
    return bool(level_observation(anchor, quote, Condition(
        kind="at_or_below" if policy.start == "below" else "at_or_above",
        source="mt4_r_v1" if policy.start == "r" else "mt4_exit_v1", threshold=threshold)))


def nth_close(db, acct, source, anchor, count, at):
    from .archive import stamp
    from .monthly import instant, zone

    native = stamp(anchor.get("open_time") or anchor.get("broker_time"))
    converted = instant(native, zone(acct))
    filled = anchor.get("filled_at_utc") or converted
    if filled is None or filled > at or (converted is not None and converted != filled):
        fail("FILL_TIME_UNKNOWN", "等待核实实际成交时间")
    periods = list(islice(exits.scheduled_bars(db, source, filled, at), count))
    return periods[-1][1] if len(periods) == count else None


def reference(db, source, bars, offset, at):
    latest = exits.latest_complete_bar(db, source, bars, at)
    window = bars[-offset-1:]
    if (len(window) != offset + 1 or any(not b.get("source_confirmed") or not b.get("complete")
            or b.get("session_conflict") for b in window)
            or list(exits.scheduled_bars(db, source, window[0]["start"], latest["end"])) != [
                (b["start"], b["end"]) for b in window]):
        fail("ANALYSIS_INPUT_PENDING", "等待连续确认参考柱")
    return window[0], latest


def _event(db, acct, name):
    return db.scalar(select(m.Event).where(m.Event.account_id == acct.id, m.Event.source_key == name))


def review(db, acct, step, anchor, order, rule, at, check, *, position_id=None):
    c = step.condition
    policy = c.managed_exit.protection
    if not c.market:
        fail("SOURCE_BINDING_CHANGED", "保护缺少自建行情")
    if (policy.start=="r" or policy.mode=="lock") and anchor.get("risk_basis")=="unknown":
        fail("ORIGINAL_R_UNKNOWN","保护需要原始风险")
    check.update(state="waiting", stop=order["sl"], current_tp=order["tp"],
                 protection=policy.model_dump(exclude_none=True))
    if policy.once_at:
        end = nth_close(db, acct, c.managed_exit.candle, anchor, policy.once_at, at)
        if end:
            # Only an unchanged rule may carry its original frozen decision forward.
            identity = digest([step.rule_id, position_id])
            frozen = _event(db, acct, "protection:" + identity) if position_id and step.rule_id else None
            fact = frozen.payload if frozen else {}
            occurrence = digest([identity, "once"])
            if (fact.get("position_id") != position_id or fact.get("observed_at") != end
                    or fact.get("occurrence") != occurrence or at >= fact.get("execution_deadline", 0)
                    or _event(db, acct, "trail:" + occurrence)):
                fail("EXIT_WINDOW_MISSED", "指定收盘已过，请选择后续收盘")
            check.update(stop=fact["stop"], execution_deadline=fact["execution_deadline"], observed_at=end)
    if policy.mode == "candle" and policy.start == "immediate":
        return
    quote = level_quote(db, acct, step, None, at)
    hit = activation(policy, anchor, quote, c.threshold)
    if policy.mode != "candle":
        price = stop_price(policy, anchor, order, rule,
                           extreme=Decimal(quote["bid" if side(anchor) == 1 else "ask"]))
        if policy.mode != "distance" or hit:
            check["stop"] = format(price, "f")
        if hit:
            check["state"] = "preserved" if side(anchor)*(price-Decimal(order["sl"])) <= 0 else "immediate"


def mark_missed(db, acct, plan_id, version, step_id, facts, *, command_id=None):
    """Consume this occurrence only. Never stop independent risk-reducing actions."""
    from .service import event

    key = (plan_id, version, step_id)
    row = db.get(m.ConditionState, key)
    if not row:
        row = m.ConditionState(plan_id=plan_id, version=version, step_id=step_id, evidence={})
        db.add(row)
    reason = "EXIT_WINDOW_MISSED"
    trail = {**facts, "parent_step": step_id, "state": "expired", "reason": reason}
    if command_id:
        trail["command_id"] = command_id
    row.evidence = {**row.evidence, "consumed": True, "confirmed": False,
                    "reason": reason, "status": "needs_review", "trail": trail}
    prefix = "missed:" if command_id else "trail:"
    event(db, acct, "protection_missed", trail, key=prefix + facts["occurrence"],
          plan_id=plan_id, command_id=command_id)
    db.flush()


def candidate(db, acct, plan, step, pos, order, rule, identity, at):
    from .inputs import candle_capture_bar
    from .service import event

    c = step.condition
    trigger = c.managed_exit
    policy = trigger.protection
    if not c.market:
        fail("SOURCE_BINDING_CHANGED", "缺少获批行情")
    sign = side(pos.anchor)
    if (policy.start=="r" or policy.mode=="lock") and pos.anchor.get("risk_basis")=="unknown":
        fail("ORIGINAL_R_UNKNOWN","保护需要原始风险")
    once = bool(policy.once_at or policy.mode in {"lock", "cost"})
    key = "protection:" + identity
    def read(name):
        return _event(db, acct, name)

    if once and read("trail:" + digest([identity, "once"])):
        return None
    frozen = read(key) if once else None
    if frozen:
        result = {**frozen.payload, "parent_step": step.id, "ticket": order["ticket"],
                  "previous_sl": order["sl"], "tp": order["tp"]}
        if at >= result["execution_deadline"]:
            if policy.once_at:
                return mark_missed(db, acct, plan.id, plan.approved_version, step.id, result)
            fail("EXIT_WINDOW_MISSED", "一次保护已超过执行期限")
    else:
        start = max(db.get(m.Revision, (plan.id, plan.approved_version)).approved_at,
                    pos.anchor.get("filled_at_utc") or pos.anchor.get("observation_floor") or 0)
        facts = {"revision_id": c.market.revision_id, "mode": policy.mode}
        args = {}
        if policy.mode != "candle" or policy.start != "immediate":
            armed = read("armed:" + identity)
            if not armed or policy.mode == "distance":
                quote = level_quote(db, acct, step, None, at)
                observed = quote["observed_at"]
                if observed < start or observed > at or at - observed >= 30000:
                    return None
                if not armed and not activation(policy, pos.anchor, quote, c.threshold):
                    return None
                name = "bid" if sign == 1 else "ask"
                if not quote.get(name):
                    fail("QUOTE_STALE", "缺少持仓报价侧")
                facts.update(observed_at=observed, quote_side=name, price=quote[name])
                if not armed:
                    event(db, acct, "protection_armed", facts.copy(), key="armed:" + identity, plan_id=plan.id)
                    start = observed
                if policy.mode == "distance":
                    state = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
                    last = (state.evidence if state else {}).get("extreme")
                    if last and observed < last["observed_at"]:
                        return None
                    best = Decimal(quote[name])
                    if last and sign * (best - Decimal(last["price"])) <= 0:
                        best = Decimal(last["price"])
                    else:
                        if not state:
                            state = m.ConditionState(plan_id=plan.id, version=plan.approved_version,
                                                     step_id=step.id, evidence={})
                            db.add(state)
                        state.evidence = {**state.evidence, "extreme": facts.copy()}
                        db.flush()
                    args["extreme"] = best
                    facts["extreme"] = str(best)
            if armed:
                start = armed.payload["observed_at"]
                if policy.mode in {"lock", "cost"}:
                    observed = start
                    facts.update(armed.payload)
                    if at >= observed + 30000:
                        fail("EXIT_WINDOW_MISSED", "一次保护已超过执行期限")
        if policy.mode == "candle":
            source = trigger.candle
            if policy.once_at:
                end = nth_close(db, acct, source, pos.anchor, policy.once_at, at)
                if not end:
                    return None
                if end <= start or at >= end + 1800000:
                    return mark_missed(db, acct, plan.id, plan.approved_version, step.id, dict(
                        **facts, **source.model_dump(exclude={"revision_id"}), position_id=pos.id,
                        occurrence=digest([identity, "once"]), once_at=policy.once_at, offset=policy.offset,
                        observed_at=end, execution_deadline=end+1800000, ticket=order["ticket"],
                        previous_sl=order["sl"], tp=order["tp"], side=pos.anchor["order_type"]))
            # A short disruption can span multiple M1 closes. Read the approved
            # close, while using the actual clock for readiness and expiry.
            window = {"before": end} if policy.once_at else {}
            bars = exits.candles(db, source, step.intent.symbol, at, policy.offset + 2, **window)
            bar, latest = reference(db, source, bars, policy.offset, end if policy.once_at else at)
            observed = latest["end"]
            if observed <= start or at >= observed + 1800000 or (policy.once_at and end != observed):
                return None
            args["bar"] = bar
            facts.update(observed_at=observed, bar_start=bar["start"], bar_end=bar["end"],
                         high=str(bar["high"]), low=str(bar["low"]), side=pos.anchor["order_type"],
                         ticket=order["ticket"], once_at=policy.once_at, offset=policy.offset,
                         atr_multiplier=policy.atr, **source.model_dump())
            if policy.atr:
                binding = SimpleNamespace(**c.market.model_dump(), timeframe=source.timeframe)
                sample = candle_capture_bar(db, binding, bar["start"], at=at, **({"atr_period":policy.atr_period} if policy.atr_period else {}))
                if sample["bar"]["end"] != bar["end"] or any(
                        Decimal(str(sample["bar"][k])) != Decimal(str(bar[k])) for k in ("low", "high")):
                    fail("ANALYSIS_INPUT_PENDING", "参考柱行情已变更")
                facts["atr_period"] = policy.atr_period or 14
                args["atr"] = facts["atr"] = sample["atr"]
        target = stop_price(policy, pos.anchor, order, rule, **args)
        marker = "once" if once else str(target) if policy.mode == "distance" else observed
        occurrence = digest([identity, marker])
        if read("trail:" + occurrence):
            return None
        result = dict(facts, parent_step=step.id, position_id=pos.id, previous_sl=order["sl"], tp=order["tp"],
                      occurrence=occurrence, stop=format(target, "f"),
                      execution_deadline=observed + (1800000 if policy.mode == "candle" else 30000))
        if once:
            event(db, acct, "protection_frozen", result, key=key, plan_id=plan.id)
    current = Decimal(order["sl"])
    if current <= 0:
        fail("STOP_REQUIRED", "原止损缺失")
    target = Decimal(result["stop"])
    if target <= 0 or any(sign*(target-bound) <= 0 for bound in (
            current, Decimal(pos.anchor.get("risk_sl") or pos.anchor["sl"]))):
        event(db, acct, "trail_preserved", result, key="trail:" + result["occurrence"], plan_id=plan.id)
        exits.remember_trail(db, plan, step, {**result, "state": "preserved"})
        return None
    return result


def revalidate_guard(db, acct, cmd, proof, at):
    """Handle an intervening *verified* tighten before an unsent candle guard.

    verify_run has already checked assignment generation, current ticket and
    exact broker snapshot. Only the previous SL can advance on that same order.
    The authorized target, TP, quantity and occurrence never change.
    """
    from .domain import order_hash
    from .service import event

    order = next((o for o in acct.snapshot["orders"] if o["ticket"] == cmd.payload["ticket"]), None)
    if not order or order_hash(order) == cmd.payload["expected_order_hash"]:
        return True
    row = db.get(m.ConditionState, (cmd.plan_id, cmd.version, proof["parent_step"]))
    if not row or (row.evidence.get("trail") or {}).get("command_id") != cmd.id:
        fail("MANAGEMENT_CONFLICT", "挂起保护记录与原指令不一致")
    old_sl = row.evidence["trail"].get("previous_sl")
    if (not old_sl or not proof.get("stop") or order["status"] != "position"
            or order_hash({**order, "sl": old_sl}) != cmd.payload["expected_order_hash"]
            or side(order) * (Decimal(order["sl"]) - Decimal(old_sl)) <= 0
            or Decimal(cmd.payload["sl"]) != Decimal(proof["stop"])):
        fail("TICKET_CONFLICT", "挂起保护的原持仓已变化，请核对")
    facts = {**row.evidence["trail"], "previous_sl": order["sl"]}
    if side(order) * (Decimal(proof["stop"]) - Decimal(order["sl"])) <= 0:
        cmd.state, cmd.updated_at = "expired", at
        cmd.result = {"reason": "ALREADY_PROTECTED", "preserved": True}
        facts.pop("command_id", None)
        facts.update(state="preserved", reason="ALREADY_PROTECTED")
        row.evidence = {**row.evidence, "consumed": True, "confirmed": True, "trail": facts}
        event(db, acct, "trail_preserved", facts, key="preserved:" + cmd.id, plan_id=cmd.plan_id)
        return False
    cmd.payload = {**cmd.payload, "expected_order_hash": order_hash(order)}
    row.evidence = {**row.evidence, "trail": facts}
    event(db, acct, "guard_revalidated", {"current_sl": order["sl"], "target_sl": proof["stop"],
          "ticket": order["ticket"]}, plan_id=cmd.plan_id, command_id=cmd.id)
    return True


def settled_once(db, acct, step, position_id):
    """Trail commands are keyed by occurrence, not by the editable step alias."""
    guard = step.condition.managed_exit
    if not position_id or not step.rule_id or not guard or not guard.protection or not guard.protection.once_at:
        return None
    occurrence = digest([digest([step.rule_id, position_id]), "once"])
    done = db.scalar(select(m.Event).where(m.Event.account_id == acct.id, m.Event.source_key == "trail:" + occurrence))
    if not done:
        return None
    if done.payload.get("position_id") != position_id:
        fail("RECONCILIATION_REQUIRED", "一次保护持仓不一致")
    if done.kind == "protection_missed":
        return {"state": "expired", "command_id": None}
    if done.kind == "trail_preserved":
        return {"state":"completed", "command_id":None}
    cmd = db.get(m.Command, done.command_id) if done.command_id else None
    if not cmd or cmd.account_id != acct.id or cmd.intent_hash != occurrence:
        fail("RECONCILIATION_REQUIRED", "一次保护指令不匹配")
    if cmd.state == "expired" and cmd.generation is None and (cmd.result or {}).get("preserved") is True:
        return {"state": "completed", "command_id": None}
    from .triggers import command_outcome
    if command_outcome(cmd) in {"not_sent", "rejected"}:
        return {"state": cmd.state, "command_id": cmd.id}
    if cmd.state != "succeeded" or not (cmd.result or {}).get("snapshot_confirmed_at"):
        fail("RECONCILIATION_REQUIRED", "一次保护尚未核实，请先核对原指令")
    return {"state":"completed", "command_id":cmd.id}


def observe_inflight(db, acct, plans, at):
    """Observe during a pending amendment without issuing a second command."""
    from pydantic import ValidationError

    from ..capabilities.context import CapabilityError
    from .schemas import PlanSpec

    for plan in plans:
        if plan.state not in {"active", "paused_entries"}:
            continue
        try:
            spec = PlanSpec.model_validate(db.get(m.Revision, (plan.id, plan.approved_version)).spec)
        except ValidationError:
            continue
        if spec.management_due(at):
            continue
        for step in spec.steps:
            if step.condition.kind != "protection_v1" or step.after:
                continue
            binding = db.get(m.ConditionState, (plan.id, plan.approved_version, step.intent.position_step))
            if not binding or binding.evidence.get("transferred_to"):
                continue
            try:
                exits.trail_candidate(db, acct, plan, step, at)
            except CapabilityError:
                # Dispatch rechecks all inputs and reports a blocked action after reconciliation.
                continue


def inherit_progress(db, plan, spec, previous):
    """An unchanged rule on the same holding keeps its sample and execution state."""
    if not previous:
        return
    prior = db.get(m.Revision, previous)
    from .schemas import PlanSpec

    by_id = {s.rule_id:s for s in PlanSpec.model_validate(prior.spec).steps if s.rule_id}
    db.flush()
    for step in spec.steps:
        old = by_id.get(step.rule_id)
        if not old or not (step.portions or step.exit_window_seconds or step.condition.kind in {"protection_v1","boundary_v1"}):
            continue
        row = db.get(m.ConditionState, (*previous, old.id))
        if not row:
            continue
        prior_binding = db.get(m.ConditionState, (*previous, old.trigger or old.intent.position_step))
        current = db.get(m.ConditionState, (plan.id, plan.version, step.trigger or step.intent.position_step))
        if not prior_binding or not current or not current.evidence.get("position_id") or (
                prior_binding.evidence.get("position_id")!=current.evidence["position_id"]):
            continue
        data = row.evidence
        if data.get("portion") and not data.get("consumed"):
            fail("RECONCILIATION_REQUIRED","分批退出仍待核实")
        fields = {k:data[k] for k in ("extreme","trail","boundary","drawdown","checked_close","exit_sample","consumed","confirmed","portion","targets",
                                      "command_id","reason") if k in data}
        if not fields:
            continue
        dest = db.get(m.ConditionState,(plan.id,plan.version,step.id))
        if dest:
            dest.evidence = {**fields, **dest.evidence}
        else:
            db.add(m.ConditionState(plan_id=plan.id,version=plan.version,step_id=step.id,evidence=fields))
