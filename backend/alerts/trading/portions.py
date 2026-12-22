"""One reservation per confirmed condition, shared across defensive and target exits."""
from decimal import Decimal

from sqlalchemy import select

from . import models as m
from .domain import digest, fail
from .exits import fixed_lots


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


def signal_key(step, positions):
    body = step.condition.model_dump(exclude_none=True, exclude={"market"})
    if step.condition.threshold:
        body["threshold"] = format(Decimal(step.condition.threshold).normalize(), "f")
    if step.condition.source == "mt4_r_v1" or step.condition.kind == "after_bars":
        body["reference"] = positions.get(step.trigger, step.trigger)
    return digest(body)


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
                        "at_time", "after_bars", "net_profit", "boundary_v1"}):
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
    root = digest(members)
    epoch, existing, retired = history(db, acct, root)
    scope = digest([root, epoch]) if epoch else root
    prefix = "portion:" + scope + ":"
    used = {item["signal_key"] for item in existing}
    if existing and existing[0]["count"] != first.portions:
        fail("SHARE_UNEXECUTABLE", "已有分批进度，须核对余仓后再调整")
    if len(existing) >= first.portions:
        return
    rule = contract(acct, first.intent)
    baseline = existing[0]["baseline"] if existing else {}
    for pid in members:
        grant = owner(db, acct, pid)
        pos = db.get(m.Position, pid)
        if not grant or grant.plan_id != plan.id or grant.version != plan.approved_version or pos.status == "closed":
            fail("MANAGEMENT_CONFLICT", "须核实分批范围和管理权")
        baseline.setdefault(pid, approved[pid] or pos.remaining_lots)
    schedule = {pid: quantities(Decimal(lots), first.portions, rule) for pid, lots in baseline.items()}
    index = {s.id: i for i, s in enumerate(spec.steps)}
    for step, hit in sorted(hits, key=lambda pair: (
            pair[1]["observed_at"], index[pair[0].id], pair[0].rule_id)):
        if len(used) >= step.portions:
            break
        key = signal_key(step, positions)
        if key in used or key in retired:
            continue
        stamp = hit["observed_at"]
        deadline = min(spec.expires_at, hit.get("execution_deadline", stamp + 30000))
        if not stamp <= at < deadline:
            continue
        number = len(used) + 1
        ticket = dict(scope=scope, epoch=epoch, count=step.portions, number=number, signal_key=key, baseline=baseline,
                      amounts={pid: str(parts[number-1]) for pid, parts in schedule.items()},
                      expected={pid: str(sum(parts[number-1:])) for pid, parts in schedule.items()},
                      verified_at=at, trigger={**hit, "execution_deadline":deadline}, rule_id=step.rule_id)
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


def collect(db, acct, plan, spec, at):
    """Latch independent signals even while another portion awaits a broker reply."""
    from ..capabilities.context import CapabilityError
    from .group_exit import awaiting_tp_clearance
    from .managed_exit import evaluate
    from .market_basis import level_quote
    from .position_watch import level_observation

    suspended = blocked(db, plan, spec)
    hits = []
    revision = db.get(m.Revision, (plan.id, plan.approved_version))
    for step in spec.steps:
        full = (step.intent.close_remaining and step.targets and not step.after
                and (step.condition.market or step.condition.managed_exit))
        if not full and (not step.portions or suspended):
            continue
        row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
        if row and any(row.evidence.get(k) for k in ("portion","consumed","exit_triggered","flat_signal")):
            continue
        anchor = db.get(m.ConditionState, (plan.id, plan.approved_version, step.trigger))
        if not anchor or not anchor.evidence.get("anchor") or anchor.evidence.get("transferred_to"):
            continue
        since = revision.approved_at
        for alias in step.targets:
            member = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
            if member and member.evidence.get("anchor"):
                since = max(since, member.evidence["anchor"].get("filled_at_utc") or member.evidence["anchor"].get("observation_floor") or 0)
        if awaiting_tp_clearance(db, acct, plan, spec, step):
            continue
        try:
            if step.condition.kind == "boundary_v1":
                from .boundaries import observe
                hit = observe(db, acct, plan, step, anchor.evidence["anchor"], at)
            elif step.condition.managed_exit:
                orders = []
                if step.condition.kind == "net_profit":
                    from .handoff import verified_order
                    for alias in step.targets:
                        ref = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
                        if ref and ref.evidence.get("position_id"):
                            orders.append(verified_order(db, acct, db.get(m.Position, ref.evidence["position_id"])))
                    if len(orders) != len(step.targets):
                        continue
                hit = evaluate(db, acct, step, anchor.evidence["anchor"], at, orders=orders, since=since)
            else:
                if not step.condition.market:
                    fail("SOURCE_BINDING_CHANGED", "分批缺少获批自建行情")
                quote = level_quote(db, acct, step, None, at)
                hit = level_observation(anchor.evidence["anchor"], quote, step.condition)
            if hit and not hit.get("consume") and since <= hit["observed_at"] <= at:
                if full:
                    deadline = min(spec.expires_at, hit.get("execution_deadline",hit["observed_at"]+30000))
                    if at < deadline:
                        row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
                        if not row:
                            row = m.ConditionState(plan_id=plan.id, version=plan.approved_version,
                                                   step_id=step.id, evidence={})
                            db.add(row)
                        row.evidence = {**row.evidence, "flat_signal":{**hit, "execution_deadline":deadline}}
                        db.flush()
                else:
                    hits.append((step, hit))
        except CapabilityError as error:
            if error.code not in {"QUOTE_STALE", "DEPENDENCY_PENDING", "SOURCE_NOT_READY", "ANALYSIS_INPUT_PENDING", "EXIT_WINDOW_MISSED"}:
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
            candidate.evidence = {**prior, "portion_blocked":True, "reason":reason, "exit_triggered":False}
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


def preview_schedule(db, acct, spec, step, alias, order, rule):
    """Only an explicitly reviewed change of count starts a new allocation."""
    lots = Decimal(order["lots"])
    positions = {name:spec.positions.get(name) for name in step.targets}
    if not all(positions.values()):
        return quantities(lots, step.portions, rule), None
    root = digest(sorted(positions.values()))
    epoch, entries, retired = history(db, acct, root)
    used = {item["signal_key"] for item in entries}
    if signal_key(step, positions) in retired | used:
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
    if base != exited + lots:
        fail("RECONCILIATION_REQUIRED", "分批账面余量与实际持仓不一致")
    count = entries[0]["count"]
    if count == step.portions and not interrupted:
        return quantities(base, count, rule)[len(entries):], None
    return quantities(lots, step.portions, rule), dict(root=root, epoch=epoch+1, previous=count,
        count=step.portions, retired=sorted(used), closed=str(exited), remaining=str(lots))


def approve_reset(db, acct, plan, check):
    from .service import event

    for step in check["steps"]:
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
    if any(not row.get("position_id") for row in bindings):
        return None
    members = {row["position_id"]:row for row in bindings}
    root = digest(sorted(members))
    count = first["portions"]
    current = {p.id:p for p in owned}
    moved = any(row.get("transferred_to") for row in bindings)
    if moved or plan.state in {"transferred","released"} or (plan.state=="archived" and
            db.scalar(select(m.Event.id).where(m.Event.account_id==acct.id,m.Event.plan_id==plan.id,
                m.Event.kind.in_({"position_transferred","management_released"})).limit(1))):
        # A previous owner must not expose later managers' orders.
        return None
    _, parts, _ = history(db,acct,root)
    if parts and parts[0]["count"] != count:
        return None
    commands = {}
    if parts:
        requests = {"batch:"+digest([acct.id,part["scope"],part["number"],pid]):(part["number"],pid)
                    for part in parts for pid in members}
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
        if contract:
            try:
                schedule = [str(value) for value in quantities(baseline,count,contract)]
            except CapabilityError:
                pass
        details.append(dict(ticket=position.ticket,position_id=pid,sl=order["sl"] if order and verified else None,
                            verified=bool(verified and other>=0 and not pending),schedule=schedule,
                            **{k:str(v) for k,v in amounts.items()}))
    finished = sum(all((part["number"],pid) in complete for pid in members) for part in parts)
    return dict(count=count,conditions=len(candidates),reserved=len(parts),completed=finished,
                verified=all(item["verified"] for item in details),members=details,
                **{k:str(v) for k,v in totals.items()})
