"""One reservation per confirmed condition, shared across defensive and target exits."""
from decimal import ROUND_CEILING, Decimal

from sqlalchemy import select

from . import models as m
from .domain import digest, fail
from .exits import fixed_lots


def queue_review(spec, checks=()):
    """Upper bound for simultaneous exits. Never turn an estimate into extra authorization."""
    exits = [s for s in spec.steps if s.module=="exit"]
    if not any(s.exit_window_seconds for s in exits):
        return {}
    rows = []
    covered = set()
    parents=[s for s in spec.steps if s.condition.scale]
    ahead = sum(1 for s in parents if s.condition.scale.daily or
                s.condition.scale.once and s.condition.scale.once.confirmation=="intrabar")
    # All shared conditions use the same approved per-ticket schedule.
    remaining = min((len(target["schedule"]) for check in checks
                     for target in check.get("targets", []) if "schedule" in target), default=None)
    reserved = 0
    for step in sorted(exits,key=lambda s:(not s.intent.close_remaining,s.priority)):
        targets = set(step.targets or [step.intent.position_step])
        for parent in parents:
            if step.id in parent.condition.scale.flatten:
                check=next((c for c in checks if c.get("step_id")==parent.id),{})
                policy=parent.condition.scale
                count=min(spec.max_adds-check.get("adds",0),len(policy.ladder)+int(bool(policy.once)))
                targets.update((parent.id,i) for i in range(count))
        count = len(targets-covered)
        if step.intent.close_remaining:
            covered.update(targets)
        if step.portions:
            if targets & covered or reserved >= (remaining if remaining is not None else step.portions):
                count = 0
            elif count:
                reserved += 1
        if step.exit_window_seconds:
            trigger = step.condition.managed_exit
            close = step.condition.kind in {"close_above","close_below","line_above","line_below","at_time","after_bars"}
            if trigger and trigger.boundary:
                close = trigger.boundary.confirmation=="close"
            rows.append(dict(step_id=step.id, targets=len(targets), ahead=ahead, commands=count,
                             seconds=step.exit_window_seconds, default_seconds=1800 if close else 30,
                             suggested_seconds=1800 if close else (90 if ahead+count>=5 else 30),
                             source={"net_profit":"broker_snapshot","at_time":"clock"}.get(step.condition.kind,"composite"),
                             max_spread=step.intent.max_spread,max_deviation=step.intent.max_deviation))
        ahead += count
    return {"exit_queue":{"maximum":ahead,"rules":rows,"remaining_portions":remaining}}


def quantities(lots, count, rule):
    step = Decimal(rule["lot_step"])
    unit = (lots // step // count) * step
    remaining = lots
    amounts = []
    for i in range(count):
        amount = fixed_lots(remaining if i == count - 1 else unit, remaining, rule)
        amounts.append(amount)
        remaining -= amount
    return amounts


def touch_exit(spec, step):
    return spec.touch and step.module == "exit" and step.trigger == spec.steps[0].id


def distribute(amount, balances, rule):
    """Prefer earlier tickets, but only if the suffix can make up the exact difference."""
    unit = Decimal(rule["lot_step"])
    minimum = int((Decimal(rule["lot_min"]) / unit).to_integral_value(rounding=ROUND_CEILING))
    maximum = int(Decimal(rule["lot_max"]) // unit)
    if amount <= 0 or amount % unit:
        fail("SHARE_UNEXECUTABLE", "合计退出量不符合手数步长")
    # Legal quantities are zero, full close, or a partial close leaving at least one minimum.
    # Keep intervals of reachable integer steps instead of enumerating every lot step.
    choices = {}
    reachable = [(0, 0)]
    for pid, lots in reversed(list(balances.items())):
        if lots < 0 or lots % unit:
            fail("SHARE_UNEXECUTABLE", "持仓数量不符合手数步长")
        size = int(lots // unit)
        options = [(0, 0)]
        if minimum <= size <= maximum:
            options.append((size, size))
        if min(maximum, size - minimum) >= minimum:
            options.append((minimum, min(maximum, size - minimum)))
        windows = [(lo + a, hi + b, hi, a) for lo, hi in options for a, b in reachable]
        choices[pid] = windows
        reachable = []
        for lo, hi, _, _ in sorted(windows):
            if reachable and lo <= reachable[-1][1] + 1:
                reachable[-1] = (reachable[-1][0], max(hi, reachable[-1][1]))
            else:
                reachable.append((lo, hi))
    left = int(amount // unit)
    result = {}
    for pid, lots in balances.items():
        take = max((min(cap, left - floor) for lo, hi, cap, floor in choices[pid] if lo <= left <= hi), default=-1)
        if take < 0:
            fail("SHARE_UNEXECUTABLE", "无法按获批数量合法分配到各票")
        if take:
            result[pid] = fixed_lots(take * unit, lots, rule)
            left -= take
    if left:
        fail("SHARE_UNEXECUTABLE", "退出数量超过可平仓位")
    return result


def touch_schedule(baseline, count, rule):
    balances = {pid: Decimal(lots) for pid, lots in baseline.items()}
    total = sum(balances.values(), Decimal(0))
    schedule = {pid: [] for pid in balances}
    for amount in quantities(total, count, {**rule, "lot_max": total}):
        allocation = distribute(amount, balances, rule)
        for pid in balances:
            lots = allocation.get(pid, Decimal(0))
            balances[pid] -= lots
            schedule[pid].append(lots)
    return schedule


def _legacy_body(step, positions):
    body = step.condition.model_dump(exclude_none=True, exclude={"market"})
    if trigger := body.get("managed_exit"):
        for name in ("drawdown_r","below_r"):
            if trigger.get(name):
                trigger[name] = format(Decimal(trigger[name]).normalize(),"f")
    if step.condition.threshold:
        body["threshold"] = format(Decimal(step.condition.threshold).normalize(), "f")
    if step.condition.source == "mt4_r_v1" or step.condition.kind in {"after_bars", "drawdown_r"}:
        body["reference"] = positions.get(step.trigger, step.trigger)
    return body


def signal_key(step, positions):
    body = _legacy_body(step, positions)
    if step.condition.market:
        body["market"] = step.condition.market.model_dump(exclude_none=True)
    if trigger := body.get("managed_exit"):
        trigger.pop("window_minutes", None)
        if boundary := trigger.get("boundary"):
            if boundary.get("price"):
                boundary["price"] = format(Decimal(boundary["price"]).normalize(), "f")
            if boundary["confirmation"] != "retest":
                boundary.pop("retest_bars", None)
            if boundary["basis"] == "price" and boundary["confirmation"] == "close":
                # Protection and ordinary price exits both use the same inclusive candle close.
                body["kind"] = "close_" + boundary["direction"]
                body["threshold"] = boundary["price"]
                trigger.pop("boundary")
                body.pop("market", None)  # the confirmed candle already pins the revision
        for point in trigger.get("points", []):
            if "price" in point:
                point["price"] = format(Decimal(point["price"]).normalize(), "f")
    return "v2:" + digest(body)


def _legacy_aliases(db, acct, keys):
    """Reconstruct pre-v2 keys from approved steps, without rewriting reservation events."""
    from .schemas import Step

    legacy = {k for k in keys if not k.startswith("v2:")}
    if not legacy:
        return set()
    aliases = set()
    rows = db.scalars(select(m.ConditionState).join(m.Plan, m.Plan.id == m.ConditionState.plan_id)
        .where(m.Plan.account_id == acct.id,
               m.ConditionState.evidence["portion"]["signal_key"].as_string().in_(legacy)))
    for row in rows:
        rev = db.get(m.Revision,(row.plan_id,row.version))
        original = next((s for s in rev.spec["steps"] if s["id"]==row.step_id),None)
        if not rev.approved_at or not original or not original.get("portions"):
            continue
        step = Step.model_validate(original)
        anchor = db.get(m.ConditionState,(row.plan_id,row.version,step.trigger))
        positions = {step.trigger:anchor.evidence.get("position_id")} if anchor else {}
        old = digest(_legacy_body(step,positions))
        if old != row.evidence["portion"]["signal_key"]:
            continue
        aliases.add(signal_key(step,positions))
        legacy.discard(old)
    if legacy:
        fail("RECONCILIATION_REQUIRED", "无法核实旧分批条件，请核对原批准版本")
    return aliases


def consumed(step, positions, keys):
    # Historical reservations did not bind market revisions. Fail closed for those keys.
    if signal_key(step, positions) in keys:
        return True
    if not any(not key.startswith("v2:") for key in keys):
        return False
    body = _legacy_body(step, positions)
    if digest(body) in keys:
        return True
    if trigger := body.get("managed_exit"):
        trigger["window_minutes"] = 30
        return digest(body) in keys
    return False


def validate(spec):
    shared = [s for s in spec.steps if s.portions]
    if not shared:
        return
    scope = set(shared[0].targets)
    keys = set()
    for step in spec.steps:
        if step.portions:
            if (spec.schema_version != 2 or not step.exit_scope or step.after or spec.split_entry
                    or step.intent.action != "close" or step.intent.lots is not None or step.intent.close_remaining
                    or step.intent.original_fraction or step.target_lots or step.portions != shared[0].portions
                    or set(step.targets) != scope or step.condition.kind not in {
                        "at_or_above", "at_or_below", "close_above", "close_below", "line_above", "line_below",
                        "at_time", "after_bars", "net_profit", "drawdown_r", "boundary_v1"}):
                raise ValueError("One explicit shared scope and quantity policy required")
            key = signal_key(step, {})
            if key in keys:
                raise ValueError("Duplicate shared exit condition")
            keys.add(key)
        elif step.intent.action == "close" and not step.intent.close_remaining and (
                scope.intersection(step.targets or [step.intent.position_step])):
            raise ValueError("Shared portions overlap an independent partial close")
        elif step.module == "add" and step.id in scope:
            raise ValueError("Add new holdings only after approval of their actual quantity")


def reserve(db, acct, plan, spec, hits, at):
    """Caller holds the account transaction lock. Unique event keys fence concurrent workers."""
    from .order_target import contract
    from .revisions import owner
    from .service import event

    if not hits:
        return
    first = hits[0][0]
    positions = {}
    approved = {}
    for alias in first.targets:
        state = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
        if not state or not state.evidence.get("position_id") or state.evidence.get("transferred_to"):
            return
        positions[alias] = state.evidence["position_id"]
        approved[positions[alias]] = state.evidence.get("portion_basis")
    members = sorted(positions.values())
    if len(set(members)) != len(members):
        fail("MANAGEMENT_CONFLICT", "重复分批持仓")
    aggregate = touch_exit(spec, first)
    if aggregate:
        # A late fill must not create another first portion under a different membership hash.
        for row in db.scalars(select(m.ConditionState).where(m.ConditionState.plan_id == plan.id,
                m.ConditionState.version == plan.approved_version)):
            prior = row.evidence.get("portion")
            if prior and set(prior["baseline"]) != set(members):
                fail("POSITION_CHANGED", "分批预留后首仓范围已改变，请核对余仓")
    root = digest(members)
    epoch, existing, retired = history(db, acct, root)
    scope = digest([root, epoch]) if epoch else root
    prefix = "portion:" + scope + ":"
    used = {item["signal_key"] for item in existing}
    aliases = _legacy_aliases(db, acct, used | retired)
    if existing and existing[0]["count"] != first.portions:
        fail("SHARE_UNEXECUTABLE", "已有分批进度，须核对余仓后再调整")
    if len(existing) >= first.portions:
        return
    rule = contract(acct, first.intent)
    baseline = dict(existing[0]["baseline"]) if existing else {}
    for pid in (positions.values() if aggregate else members):
        grant = owner(db, acct, pid)
        pos = db.get(m.Position, pid)
        if aggregate and pos and pos.account_id == acct.id and pos.status == "closed":
            baseline.setdefault(pid, "0")
            continue
        if not grant or grant.plan_id != plan.id or grant.version != plan.approved_version or pos.status == "closed":
            fail("MANAGEMENT_CONFLICT", "须核实分批范围和管理权")
        baseline.setdefault(pid, approved[pid] or pos.remaining_lots)
    if aggregate:
        if existing:
            saved = existing[0].get("touch_schedule")
            if not saved or set(saved) != set(members):
                fail("SHARE_UNEXECUTABLE", "缺少原分批预留记录，请核对余仓")
            schedule = {pid: list(map(Decimal, amounts)) for pid, amounts in saved.items()}
        else:
            schedule = touch_schedule(baseline, first.portions, rule)
    else:
        schedule = {pid: quantities(Decimal(lots), first.portions, rule) for pid, lots in baseline.items()}
    index = {s.id: i for i, s in enumerate(spec.steps)}
    for step, hit in sorted(hits, key=lambda pair: (
            pair[1]["observed_at"], index[pair[0].id], pair[0].rule_id)):
        if len(used) >= step.portions:
            break
        key = signal_key(step, positions)
        if consumed(step, positions, used | retired | aliases):
            continue
        stamp = hit["observed_at"]
        deadline = spec.bounded(hit.get("execution_deadline", stamp + 30000))
        if not stamp <= at < deadline:
            continue
        number = len(used) + 1
        ticket = dict(scope=scope, epoch=epoch, count=step.portions, number=number, signal_key=key, baseline=baseline,
                      amounts={pid: str(parts[number-1]) for pid, parts in schedule.items()},
                      expected={pid: str(sum(parts[number-1:])) for pid, parts in schedule.items()},
                      verified_at=at, trigger={**hit, "execution_deadline":deadline}, rule_id=step.rule_id)
        if aggregate:
            ticket["amounts"] = {pid: amount for pid, amount in ticket["amounts"].items() if Decimal(amount)}
            ticket["touch_schedule"] = {pid: list(map(str, parts)) for pid, parts in schedule.items()}
        event(db, acct, "portion_reserved", ticket, key=prefix+str(number), plan_id=plan.id)
        row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
        if not row:
            row = m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id, evidence={})
            db.add(row)
        row.evidence = {**row.evidence, "portion":ticket}
        used.add(key)
        db.flush()


def next_reserved(db, plan, spec):
    pending = []
    for step in spec.steps:
        if not step.portions:
            continue
        row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
        if row and row.evidence.get("portion_blocked"):
            return None
        if row and not row.evidence.get("consumed") and (part := row.evidence.get("portion")):
            pending.append((part["number"], step, part["trigger"]))
    return min(pending, key=lambda p:p[0])[1:] if pending else None


def observe_exit(db, acct, plan, step, bindings, since, at, quotes):
    """Read a signal from approved inputs. No dispatch or ownership changes here."""
    from . import managed_exit
    from .handoff import verified_order
    from .market_basis import level_quote
    from .position_watch import level_observation

    alias = step.trigger or step.intent.position_step
    anchor = bindings[alias]["anchor"]
    condition = step.condition
    if condition.kind == "boundary_v1":
        from .boundaries import observe
        return observe(db, acct, plan, step, anchor, at, since=since)
    if step.exit_window_seconds and condition.kind in {"close_above","close_below","line_above","line_below"}:
        state = db.get(m.ConditionState,(plan.id,plan.approved_version,step.id))
        last = state.evidence.get("checked_close", 0) if state else 0
        return managed_exit.closed_signal(db, plan, step, since, at, last)
    if condition.kind == "net_profit":
        if acct.snapshot.get("reconcile_next_snapshot"):
            return None
        orders = []
        for item in bindings.values():
            pos = db.get(m.Position, item["position_id"])
            if pos.status != "closed":
                orders.append(verified_order(db, acct, pos))
        return managed_exit.evaluate(db, acct, step, anchor, at, orders=orders, since=since)
    if condition.managed_exit and condition.kind != "drawdown_r":
        return managed_exit.evaluate(db, acct, step, anchor, at, since=since)
    if not condition.market:
        fail("SOURCE_BINDING_CHANGED", "平仓缺少获批自建行情")
    key = (step.intent.symbol, condition.market.model_dump_json())
    if key not in quotes:
        quotes[key] = level_quote(db, acct, step, None, at)
    quote = quotes[key]
    side = "bid" if anchor["order_type"]=="buy" else "ask"
    if not quote or not quote.get(side) or not since <= quote["observed_at"] <= at:
        return None
    if step.exit_window_seconds:
        state = db.get(m.ConditionState,(plan.id,plan.approved_version,step.id))
        prior = (state.evidence.get("exit_sample") or {}) if state else {}
        if quote["observed_at"] <= prior.get("observed_at",0):
            return None
        remember(db,plan,step,exit_sample={side:quote[side],"observed_at":quote["observed_at"]},waiting_reason=None)
    if condition.kind == "drawdown_r":
        return managed_exit.drawdown(db, plan, step, anchor, quote)
    return level_observation(anchor, quote, condition)


def remember(db, plan, step, **fields):
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
    if not row:
        row = m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id, evidence={})
        db.add(row)
    row.evidence = {**row.evidence, **fields}
    db.flush()


def collect(db, acct, plan, spec, at, quotes=None):
    """Observe every opted-in exit before account-level command serialization."""
    from ..capabilities.context import CapabilityError
    from .group_exit import awaiting_tp_clearance, cancel_entry_on_exit, consume
    from .order_target import entry_command

    suspended = blocked(db, plan, spec)
    hits = []
    if quotes is None:
        quotes = {}
    revision = db.get(m.Revision, (plan.id, plan.approved_version))
    states = {row.step_id:row.evidence for row in db.scalars(select(m.ConditionState).where(
        m.ConditionState.plan_id == plan.id, m.ConditionState.version == plan.approved_version))}
    shared = any(step.portions for step in spec.steps)
    for step in spec.steps:
        full = (shared and step.intent.close_remaining and step.targets and not step.after
                and (step.condition.market or step.condition.managed_exit))
        if not (step.exit_window_seconds or full or step.portions) or (step.portions and suspended):
            continue
        fact = states.get(step.id, {})
        if any(fact.get(k) for k in ("portion", "consumed", "exit_triggered", "flat_signal", "exit_signal")):
            continue
        since = revision.approved_at
        if step.after:
            prior = states.get(step.after, {})
            command = entry_command(db, plan.id, plan.approved_version, step.after)
            if not prior.get("confirmed") and not (command and command.state == "succeeded"):
                continue
            if command:
                since = max(since, (command.result or {}).get("snapshot_confirmed_at") or command.updated_at)
        alias = step.trigger or step.intent.position_step
        bindings = {key:states.get(key, {}) for key in step.targets or [alias]}
        if step.exit_window_seconds and step.condition.kind == "at_time" and step.condition.managed_exit.execute_at <= at:
            due = step.condition.managed_exit.execute_at
            anchor = bindings.get(alias,{}).get("anchor") or {}
            if anchor and (anchor.get("filled_at_utc") or 0) > due:
                consume(db,acct,plan,step,"NO_POSITION_AT_TIME")
                continue
            if not anchor:
                entry = db.get(m.ConditionState, (plan.id,plan.approved_version,alias))
                cmd = entry_command(db, plan.id, plan.approved_version, alias)
                if (entry and entry.evidence.get("confirmed") and not entry.evidence.get("filled")
                        or not cmd or cmd.state in {"expired","rejected"}):
                    consume(db,acct,plan,step,"NO_POSITION_AT_TIME")
                continue
        if step.intent.close_remaining and alias in bindings:
            future = {s.id for s in spec.steps if s.module in {"entry","add"} and s.id != alias}
            bindings = {k:v for k,v in bindings.items() if k not in future or v.get("position_id")}
        if any(not item.get("anchor") or not item.get("position_id") or item.get("transferred_to")
               for item in bindings.values()):
            continue
        if step.exit_window_seconds and (step.condition.source == "mt4_r_v1" or
                                         step.condition.kind in {"after_bars", "drawdown_r"}):
            ref = db.get(m.Position, bindings[alias]["position_id"])
            if not ref or (ref.status == "closed" and not touch_exit(spec, step)):
                if fact.get("reason") != "REFERENCE_CLOSED":
                    remember(db, plan, step, reason="REFERENCE_CLOSED")
                continue
        for member in bindings.values():
            anchor = member["anchor"]
            since = max(since, anchor.get("filled_at_utc") or 0, anchor.get("observation_floor") or 0)
        try:
            if awaiting_tp_clearance(db, acct, plan, spec, step):
                continue
            hit = observe_exit(db, acct, plan, step, bindings, since, at, quotes)
            if (not hit or hit["observed_at"] > at or
                    (hit["observed_at"] < since and step.condition.kind!="at_time")):
                continue
            if hit.get("consume"):
                consume(db, acct, plan, step, hit["consume"])
                continue
            stamp = hit["observed_at"]
            deadline = (stamp + step.exit_window_seconds * 1000 if step.exit_window_seconds
                        else hit.get("execution_deadline", stamp + 30000))
            hit = {**hit, "execution_deadline":spec.bounded(deadline), "verified_at":at}
            if at >= hit["execution_deadline"]:
                fail("EXIT_WINDOW_MISSED", "平仓信号已超窗")
            if spec.touch and step.intent.close_remaining:
                # An exit may wait behind another command. Never expand it to a later fill.
                hit["exit_positions"] = {alias: item["position_id"] for alias, item in bindings.items()}
            if step.portions:
                hits.append((step, hit))
            elif step.exit_window_seconds:
                scope={}
                if any(s.condition.scale and step.id in s.condition.scale.flatten for s in spec.steps):
                    from .scale_engine import freeze_scope
                    scope["scale_scope"]=freeze_scope(db,acct,plan,step,hit)
                remember(db, plan, step, exit_signal=hit, waiting_reason=None, **scope)
            else:
                remember(db, plan, step, flat_signal=hit)
            cancel_entry_on_exit(db, plan, spec, step)
        except CapabilityError as error:
            if error.code == "EXIT_WINDOW_MISSED" and step.exit_window_seconds:
                consume(db, acct, plan, step, error.code)
                db.flush()
                remember(db, plan, step, window_missed=True)
            elif step.exit_window_seconds:
                if fact.get("waiting_reason") != error.code:
                    remember(db, plan, step, waiting_reason=error.code)
            elif error.code not in {"QUOTE_STALE", "DEPENDENCY_PENDING", "SOURCE_NOT_READY",
                                   "ANALYSIS_INPUT_PENDING", "EXIT_WINDOW_MISSED"}:
                raise
    reserve(db, acct, plan, spec, hits, at)


def blocked(db, plan, spec):
    return any(step.portions and (row := db.get(m.ConditionState, (plan.id, plan.approved_version, step.id)))
               and row.evidence.get("portion_blocked") for step in spec.steps)


def suspend(db, acct, plan, step, reason):
    """Keep independent stops running while fencing this allocation and new exposure."""
    from .service import event

    row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
    if not row:
        row = m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id, evidence={})
        db.add(row)
    row.evidence = {**row.evidence, "portion_blocked": True, "reason": reason}
    for candidate in db.scalars(select(m.ConditionState).where(m.ConditionState.plan_id == plan.id,
            m.ConditionState.version == plan.approved_version)):
        prior = candidate.evidence
        if prior.get("portion") and not prior.get("consumed") and settled(db, candidate):
            candidate.evidence = {**prior, "portion_blocked":True, "blocked_by":step.id, "reason":reason, "exit_triggered":False}
    if plan.state == "active":
        plan.state = "paused_entries"
    event(db, acct, "portion_blocked", {"reason": reason, "step_id": step.id}, plan_id=plan.id,
          key=f"portion-blocked:{plan.id}:{plan.approved_version}:{step.id}")
    db.flush()


def progress(part, targets, commands):
    totals = dict(confirmed=Decimal(0), pending=Decimal(0), failed=Decimal(0))
    for target in targets:
        cmd = commands.get(target.get("command_id"))
        if target.get("confirmed") and (not cmd or cmd.state == "succeeded"):
            bucket = "confirmed"
        elif cmd:
            bucket = "failed" if cmd.state in {"expired", "rejected"} else "pending"
        else:
            continue
        totals[bucket] += Decimal(target["close_lots"])
    totals["unsent"] = sum(map(Decimal, part["amounts"].values())) - sum(totals.values())
    return {key:format(value,"f") for key,value in totals.items()}

def history(db, acct, root):
    resets = [e.payload for e in db.scalars(select(m.Event).where(
        m.Event.account_id == acct.id, m.Event.source_key.startswith("portion-reset:"+root+":")))]
    epoch = max((item["epoch"] for item in resets), default=0)
    scope = digest([root, epoch]) if epoch else root
    entries = [e.payload for e in db.scalars(select(m.Event).where(
        m.Event.account_id == acct.id, m.Event.source_key.startswith("portion:"+scope+":"))
        .order_by(m.Event.source_key))]
    return epoch, entries, {key for item in resets for key in item["retired"]}


def changed_scope(db, acct, spec, step):
    """Trace reservations through the prior owner before replacing any membership."""
    from .revisions import owner
    from .schemas import PlanSpec

    selected = {ref:spec.positions.get(ref) for ref in step.targets}
    existing = set(selected.values()) - {None}
    old = set()
    retired = set()
    for pid in existing:
        grant = owner(db,acct,pid)
        if not grant or (grant.plan_id,grant.version) in old:
            continue
        old.add((grant.plan_id,grant.version))
        prior = PlanSpec.model_validate(db.get(m.Revision,(grant.plan_id,grant.version)).spec)
        shared = next((s for s in prior.steps if s.portions),None)
        if not shared:
            continue
        members = {state.evidence.get("position_id") for state in db.scalars(select(m.ConditionState).where(
            m.ConditionState.plan_id==grant.plan_id,m.ConditionState.version==grant.version,
            m.ConditionState.step_id.in_(shared.targets)))}
        # A newly added position may be visited before an original member
        # from the same plan. Compare the complete selection once per owner.
        if not members.intersection(existing) or (members==existing and None not in selected.values()):
            continue
        if None in members:
            fail("RECONCILIATION_REQUIRED","原分批持仓身份尚未核实")
        root = digest(sorted(members))
        _, used, previous = history(db,acct,root)
        retired.update(previous)
        retired.update(part["signal_key"] for part in used)
    if not retired:
        return None
    if consumed(step, selected, retired | _legacy_aliases(db,acct,retired)):
        fail("RULE_CONSUMED","该条件已在原范围使用，请移除后重新审阅")
    return dict(retired=sorted(retired), aliases=step.targets, count=step.portions)


def preview_schedule(db, acct, spec, step, alias, order, rule, *, reset_scope=False):
    """Repartition verified remainders when approval starts a new scope epoch."""
    lots = Decimal(order["lots"])
    positions = {name:spec.positions.get(name) for name in step.targets}
    if not all(positions.values()):
        return quantities(lots, step.portions, rule), None
    root = digest(sorted(positions.values()))
    epoch, entries, retired = history(db, acct, root)
    used = {item["signal_key"] for item in entries}
    if consumed(step, positions, retired | used | _legacy_aliases(db,acct,retired | used)):
        fail("RULE_CONSUMED", "请移除已触发的分批条件")
    if not entries:
        return quantities(lots, step.portions, rule), None
    pid = positions[alias]
    base = Decimal(entries[0]["baseline"][pid])
    exited = Decimal(0)
    interrupted = False
    for item in entries:
        record = db.scalar(select(m.Event).where(m.Event.account_id == acct.id,
            m.Event.source_key == f"portion:{item['scope']}:{item['number']}"))
        rows = db.scalars(select(m.ConditionState).where(m.ConditionState.plan_id == record.plan_id)
                          .order_by(m.ConditionState.version.desc()))
        row = next((r for r in rows if (r.evidence.get("portion") or {}).get("signal_key")==item["signal_key"]
                    and r.evidence["portion"].get("scope")==item["scope"]), None)
        if not row or not settled(db, row) or not (row.evidence.get("consumed") or row.evidence.get("portion_blocked")):
            fail("RECONCILIATION_REQUIRED","尚有未核对的分批指令")
        interrupted |= not row.evidence.get("confirmed")
        exited += sum(Decimal(t["close_lots"]) for t in row.evidence.get("targets", [])
                      if t["position_id"] == pid and t.get("confirmed"))
    other = base - exited - lots
    if other:
        from .handoff import verified_order
        pos = db.get(m.Position, pid)
        if (other < 0 or not pos or pos.account_id != acct.id or pos.status != "open"
                or Decimal(pos.remaining_lots) != lots or verified_order(db, acct, pos)["ticket"] != order["ticket"]):
            fail("RECONCILIATION_REQUIRED", "分批账面余量与实际持仓不一致")
        interrupted = True
    count = entries[0]["count"]
    if count == step.portions and not interrupted and not reset_scope:
        if len(entries) >= count:
            fail("RULE_CONSUMED", "原分批份额已用尽，请核对余仓")
        return quantities(base, count, rule)[len(entries):], None
    return quantities(lots, step.portions, rule), dict(root=root, epoch=epoch+1, previous=count,
        count=step.portions, retired=sorted(used), closed=str(exited), other_closed=str(other), remaining=str(lots))


def approve_reset(db, acct, plan, check):
    from .service import event

    for step in check["steps"]:
        if change := step.get("allocation_change"):
            ids = [db.get(m.ConditionState,(plan.id,plan.version,alias)).evidence["position_id"]
                   for alias in change["aliases"]]
            root = digest(sorted(ids))
            epoch, prior, retired = history(db,acct,root)
            retired.update(change["retired"])
            retired.update(part["signal_key"] for part in prior)
            reset = dict(root=root,epoch=epoch+1,retired=sorted(retired),version=plan.version,
                         count=change["count"],members=ids)
            event(db,acct,"portion_reset",reset,plan_id=plan.id,key=f"portion-reset:{root}:{epoch+1}")
            db.flush()
            return
        resets = [target["reset"] for target in step.get("targets", []) if target.get("reset")]
        if resets:
            reset = resets[0]
            key = f"portion-reset:{reset['root']}:{reset['epoch']}"
            event(db, acct, "portion_reset", {**reset, "version":plan.version, "members":resets},
                  plan_id=plan.id, key=key)
            db.flush()
            return

def settled(db, row):
    """An unsent or definitively failed leg never counts as a fill."""
    from .triggers import command_outcome

    for item in row.evidence.get("targets", []):
        if not item.get("command_id"):
            if item.get("confirmed") or item.get("state") not in {"unsent", "closed"}:
                return False
            continue
        cmd = db.get(m.Command, item["command_id"])
        if (not cmd or cmd.plan_id != row.plan_id or cmd.state != item.get("state")
                or command_outcome(cmd) not in {"confirmed","not_sent","rejected"}
                or (cmd.state=="succeeded") != bool(item.get("confirmed"))
                or Decimal(cmd.payload["lots"]) != Decimal(item["close_lots"])):
            return False
    return True


def summary(db, acct, plan, steps, conditions, owned, review):
    """Read account-scoped fill links once per logical holding, including prior versions."""
    from ..capabilities.context import CapabilityError

    candidates = [s for s in steps if s.get("portions")]
    if not candidates:
        return None
    first = candidates[0]
    states = {row.step_id:row.evidence for row in conditions}
    bindings = [states.get(alias,{}) for alias in first["targets"]]
    touch = states.get(first.get("trigger"), {}).get("touch")
    if touch:
        by_command = {row["command_id"]: row for row in states.values()
                      if row.get("command_id") and row.get("position_id")}
        bindings = [by_command[p["cmd"]] for p in touch["parts"] if p.get("cmd") in by_command]
        if not bindings:
            return None
    if any(not row.get("position_id") for row in bindings):
        return None
    members = {row["position_id"]:row for row in bindings}
    changed = False
    if touch:
        frozen = next((row["portion"]["baseline"] for row in states.values() if row.get("portion")), None)
        if frozen and set(frozen) != set(members):
            # A later fill changes the live group, not the history of an already reserved exit.
            if not frozen.keys() <= members.keys():
                return None
            changed = True
            members = {pid: members[pid] for pid in frozen}
    root = digest(sorted(members))
    count = first["portions"]
    current = {p.id:p for p in owned}
    moved = any(row.get("transferred_to") for row in bindings)
    if moved or plan.state in {"transferred","released"} or (plan.state=="archived" and
            db.scalar(select(m.Event.id).where(m.Event.account_id==acct.id,m.Event.plan_id==plan.id,
                m.Event.kind.in_({"position_transferred","management_released"})).limit(1))):
        # Never infer a former owner's outcomes from the new manager's live positions.
        snapshot = db.scalar(select(m.Event).where(m.Event.account_id==acct.id,m.Event.plan_id==plan.id,
            m.Event.source_key==f"allocation-at-handoff:{plan.id}:{plan.approved_version}"))
        return snapshot.payload if snapshot else None
    _, parts, _ = history(db,acct,root)
    if parts and parts[0]["count"] != count:
        return None
    commands = {}
    if parts:
        requests = {"batch:"+digest([acct.id,part["scope"],part["number"],pid]):(part["number"],pid)
                    for part in parts for pid in members}
        # A new management version may no longer contain the original target rows.
        owners = select(m.Event.plan_id).where(m.Event.account_id == acct.id,
            m.Event.source_key.startswith("portion:" + parts[0]["scope"] + ":"))
        attempts = db.scalars(select(m.ConditionState).where(m.ConditionState.plan_id.in_(owners)))
        latest = {}
        for attempt in attempts:
            state = attempt.evidence
            part = state.get("portion")
            if not part or part["scope"] != parts[0]["scope"]:
                continue
            for target in state.get("targets", []):
                if prior := target.get("prior_commands"):
                    pid = target["position_id"]
                    index = part["number"], pid
                    if pid not in members or len(prior) <= latest.get(index, 0):
                        continue
                    latest[index] = len(prior)
                    original = digest([acct.id,part["scope"],part["number"],pid])
                    requests = {key:value for key,value in requests.items() if value != index}
                    requests["batch:"+digest([original, prior[-1]])] = (part["number"],pid)
        for cmd,linked in db.execute(select(m.Command,m.PositionOrder.position_id).outerjoin(m.PositionOrder,
                (m.PositionOrder.command_id==m.Command.id) & (m.PositionOrder.account_id==acct.id))
                .where(m.Command.account_id==acct.id,m.Command.request_id.in_(requests))):
            number,pid = requests[cmd.request_id]
            commands[number,pid] = (cmd,linked)
    totals = dict(baseline=Decimal(0),confirmed=Decimal(0),pending=Decimal(0),
                  remaining=Decimal(0),other_closed=Decimal(0))
    orders = {o["ticket"]:o for o in review["orders"]}
    live_tickets = {o["ticket"] for o in (acct.snapshot or {}).get("orders",[])}
    contract = next((r for r in (acct.snapshot or {}).get("instruments",[])
                     if r["symbol"]==first["intent"]["symbol"] and r["version"]==first["intent"]["rule_version"]),None)
    complete = set()
    details = []
    schedules = {}
    if touch:
        if parts:
            schedules = parts[0].get("touch_schedule", {})
        elif contract:
            try:
                schedules = touch_schedule({pid: row.get("portion_basis") or row["anchor"]["lots"]
                                            for pid, row in members.items()}, count, contract)
            except CapabilityError:
                pass
    for pid,binding in members.items():
        position = current.get(pid) or db.get(m.Position,pid)
        if not position or position.account_id != acct.id:
            return None
        baseline = Decimal(parts[0]["baseline"][pid] if parts else
                           binding.get("portion_basis") or binding["anchor"]["lots"])
        confirmed = pending = Decimal(0)
        for part in parts:
            index = part["number"],pid
            if index not in commands:
                continue
            cmd,linked = commands[index]
            amount = Decimal(cmd.payload["lots"])
            if cmd.state=="succeeded" and linked==pid and amount==Decimal(part["amounts"][pid]):
                confirmed += amount
                complete.add(index)
            elif cmd.state not in {"expired","rejected"}:
                pending += amount
        order = orders.get(position.ticket)
        remaining = Decimal(position.remaining_lots)
        reconciled = review["complete"] and not (acct.snapshot or {}).get("reconcile_next_snapshot")
        verified = reconciled and (
            (position.status=="closed" and not remaining and position.ticket not in live_tickets) or
            (pid in current and position.status=="open" and order and Decimal(order["lots"])==remaining))
        other = baseline-confirmed-remaining
        amounts = dict(baseline=baseline, confirmed=confirmed, pending=pending,remaining=remaining,other_closed=other)
        for key,value in amounts.items():
            totals[key] += value
        schedule = []
        if touch:
            schedule = list(map(str, schedules.get(pid, [])))
        elif contract:
            try:
                schedule = [str(value) for value in quantities(baseline,count,contract)]
            except CapabilityError:
                pass
        details.append(dict(ticket=position.ticket,position_id=pid,sl=order["sl"] if order and verified else None,
                            verified=bool(verified and other>=0 and not pending),schedule=schedule,
                            **{k:str(v) for k,v in amounts.items()}))
    finished = sum(all((part["number"],pid) in complete for pid in part["amounts"]) for part in parts)
    return dict(count=count,conditions=len(candidates),reserved=len(parts),completed=finished,
                verified=not changed and all(item["verified"] for item in details),members=details,
                **{k:str(v) for k,v in totals.items()})
