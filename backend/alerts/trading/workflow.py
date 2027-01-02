"""Read-only account projection. Never use a presentation phase as authority."""

from collections import defaultdict
from decimal import Decimal

from sqlalchemy import any_, func, select, tuple_

from ..storage import Preference, now_ms
from . import models as m
from .domain import ACTIVE, FRESH_MS, blockers, digest, fail, verified_stop
from .entry_signal import summary
from .plan_outcome import outcome_code, withdrawal_reason
from .watch_policy import workflow_allowed

END = {"completed", "expired", "released", "transferred", "archived"}
GROUPS = ("processing", "watching", "ended")


def has_management(spec):
    return any(step.get("module") in ("exit", "protection", "add")
               or step.get("intent", {}).get("position_step")
               or ((step.get("condition") or {}).get("capture") or {}).get("protect_fill")
               for step in spec.get("steps", []))


def classify(plan, spec, states, facts, owned, pending, conflict, *, verified=False, settled=False, manual_pause=False):
    """Highest-priority user decision wins. Background work may still be running."""
    state = plan.state
    if "unknown" in states:
        return "processing", "unknown", "reconcile"
    active = any(s in ACTIVE for s in states)
    if state == "expired" and owned and not (active or pending or conflict):
        return (
            "processing",
            "renewal",
            "renew" if plan.version == plan.approved_version else "review",
        )
    if conflict or (state in END and (active or pending or owned)):
        return "processing", "reconcile", "reconcile"
    if (
        state == "paused_entries"
        and not (active or pending or owned)
        and any(
            f.get("reason") == "entry_cancelled"
            and f.get("confirmed")
            and f.get("consumed")
            and f.get("status") == "needs_review"
            for f in facts
        )
    ):
        if plan.version != plan.approved_version:
            return "processing", "candidate", "review"
        return "processing", "reapproval", "adjust"
    if any(
        (f.get("status") == "needs_review" and not (
            settled and state == "expired" and f.get("reason") == "entry_cancelled"
            and f.get("confirmed") and f.get("consumed") and f.get("filled") is False))
        or (f.get("guard_waiting") and f["guard_waiting"] != "DEPENDENCY_PENDING")
        or ((f.get("fill_guard") or {}).get("state") or {}).get("status") == "needs_review"
        or f.get("cancellation_conflict")
        or f.get("exit_interrupted")
        or f.get("portion_blocked")
        or f.get("window_missed")
        or f.get("interrupted")
        or f.get("reason") in ("REFERENCE_CLOSED", "EXIT_WINDOW_MISSED", "ENTRY_WINDOW_MISSED")
        for f in facts
    ):
        return "processing", "reconcile", "reconcile"
    if any(f.get("quality_review") for f in facts):
        return "processing", "quality_review", "track"
    if settled and state in {"expired", "released", "transferred"} and not (owned or pending or active or set(states) & {"rejected", "expired"}):
        return "ended", state, "review_result"
    if state in END:
        if state == "completed" and verified and plan.approved_version and not set(states) & {"rejected", "expired"}:
            return "ended", state, "review_result"
        return "processing", state, "review_result"
    if (manual_pause and state == "paused_entries" and owned and plan.approved_version and has_management(spec)
            and not pending and not set(states) & {"expired", "rejected"}):
        return "watching", "paused_managed", "resume"
    if state == "paused_entries":
        return "processing", "paused", "reconcile" if pending else "resume"
    if state == "active" and ("expired" in states or "rejected" in states):
        if owned or pending or active or "expired" in states:
            return "processing", "reconcile", "reconcile"
        return "processing", "rejected", "review"
    if active and state == "active" and plan.approved_version:
        return (
            "watching",
            "queued" if all(s not in ("executing", "dispatched") for s in states) else "receipt",
            "track",
        )
    if state == "stopped":
        if "rejected" in states and not (owned or pending):
            return "processing", "rejected", "review"
        return "processing", "stopped", "reconcile" if pending else "resume"
    if state != "active" and plan.approved_version and plan.version != plan.approved_version:
        return "processing", "candidate", "review"
    if state == "draft":
        if not spec.get("steps") and (spec.get("management_rules") or spec.get("pending_scale")):
            return "processing", "unbound", "join"
        return "processing", "review", "review"
    if state == "approved":
        return "processing", "start", "activate"
    if state != "active" or not plan.approved_version:
        return "processing", "reconcile", "reconcile"
    if pending:
        return "watching", "pending", "track"
    if owned:
        if has_management(spec):
            return "watching", "managed", "track"
        return "processing", "unmanaged", "adjust"
    return "watching", "observing", "track"


def touch_stops(db, acct, plan, commands, positions, orders, *, scoped=False):
    """Validate every original fill and any authoritative pre-fill stop changes."""
    from .positions import current_openings, same_order
    from .reconciliation import matches
    entries = {}
    for cmd in commands:
        result = cmd.result or {}
        receipt = result.get("order") or {}
        if (cmd.version != plan.approved_version or cmd.state != "succeeded"
                or result.get("broker_verified") is not True or not receipt.get("ticket")):
            continue
        action = cmd.payload.get("action")
        if action == "open" and receipt["status"] in {"pending", "position"}:
            if Decimal(receipt.get("sl") or 0) == Decimal(cmd.payload.get("sl") or 0) > 0:
                entries[cmd.id] = receipt
        elif action == "modify" and receipt.get("status") == "pending":
            for ident, prior in entries.items():
                if (cmd.payload.get("ticket") == prior["ticket"] and matches(prior, receipt)
                        and Decimal(receipt.get("sl") or 0) == Decimal(cmd.payload.get("sl") or prior["sl"]) > 0):
                    entries[ident] = receipt
    openings = current_openings(db, acct, positions)
    for pos in positions:
        entry = entries.get(pos.origin_key)
        order = orders.get(pos.ticket)
        expected = entry
        if scoped and entry and order:
            from ..capabilities.context import CapabilityError
            from .handoff import verified_order
            try:
                expected = verified_order(db, acct, pos)
            except CapabilityError:
                return False
        if (pos.source_plan_id != plan.id or not entry or not order
                or not matches(entry, pos.anchor, command_id=pos.origin_key)
                or not same_order(pos, order, openings)
                or any(Decimal(order.get(k) or 0) != Decimal(expected.get(k) or 0) for k in ("sl", "tp"))):
            return False
    return bool(positions)


def confirmed_fixed_stop(plan, spec, commands, positions, orders):
    if not plan.approved_version or spec.get("management_rules") or not positions:
        return False
    from .positions import same_order

    stops = {}
    for cmd in commands:
        result = cmd.result or {}
        order = result.get("order") or {}
        if (cmd.version == plan.approved_version and cmd.state == "succeeded"
                and cmd.payload.get("action") == "open" and result.get("broker_verified") is True
                and order.get("ticket") and order.get("status") in ("position", "pending")
                and Decimal(order.get("sl") or 0) == Decimal(cmd.payload.get("sl") or 0) > 0):
            stops[order["ticket"]] = (cmd.id, Decimal(order["sl"]))
    return all(pos.source_plan_id == plan.id and pos.ticket in stops
               and pos.ticket in orders and same_order(pos, orders[pos.ticket], {})
               and (pos.origin_key, Decimal(orders[pos.ticket].get("sl") or 0)) == stops[pos.ticket]
               for pos in positions)


def confirmed_prior_protection(db, acct, plan, spec, commands, facts, positions, orders, since):
    # Only retire the old false alarm for a single, already executed stop rule.
    steps = spec.get("steps", [])
    if len(positions) != 1 or len(steps) != 1 or steps[0].get("targets"):
        return False
    step = steps[0]
    if (step.get("module") != "protection" or not facts.get(step["id"], {}).get("exit_triggered")
            or step["intent"].get("sl_policy") != "entry_break_even_v1"):
        return False
    edits = [c for c in commands if c.version == plan.approved_version and c.step_id == step["id"]]
    from .positions import same_order

    ticket = positions[0].ticket
    if not same_order(positions[0], orders[ticket], {}):
        return False
    blocked = db.scalar(select(m.Event.payload).where(
        m.Event.account_id == acct.id, m.Event.plan_id == plan.id, m.Event.kind == "broker_action_blocked",
        m.Event.source_key == f"blocked-broker-action:{plan.id}:{plan.approved_version}:protect",
    ))
    return (blocked == {"action": "protect", "reason": "EXECUTION_NOT_READY"}
            and len(edits) == 1 and verified_stop(edits[0]) and edits[0].updated_at <= since
            and edits[0].payload["ticket"] == ticket
            and Decimal(orders[ticket]["sl"]) == Decimal(edits[0].payload["sl"]))


def risk_view(acct, at, fresh, spec, positions, pending):
    from ..capabilities.context import CapabilityError
    from .group_risk import exposure

    view = dict(limit_usd=spec.get("max_account_risk_usd"), reserved_usd=None, positions_usd=None)
    if not fresh or not (positions or pending) or not acct.snapshot.get("instruments"):
        return view
    try:
        if positions:
            _, loss = exposure(acct, {p.ticket for p in positions}, at)
            view["positions_usd"] = format(loss, "f")
        if pending:
            _, loss = exposure(acct, {p["ticket"] for p in pending}, at)
            view["reserved_usd"] = format(loss, "f")
    except (CapabilityError, ArithmeticError, KeyError, TypeError):
        # Incomplete legacy snapshots cannot establish exposure.
        pass
    return view


def known_lots(rows):
    if not rows or any(row.get("lots") is None for row in rows):
        return None
    return str(sum(Decimal(row["lots"]) for row in rows))


def upcoming(spec, facts, owned, completed_stops=()):
    result = []
    for step in spec.get("steps", []):
        key = step["id"]
        evidence = facts.get(key, {})
        if evidence.get("consumed") or evidence.get("transferred_to"):
            continue
        intent = step["intent"]
        module = step.get("module")
        if (key in completed_stops and not step.get("targets")
                and intent.get("sl_policy") == "entry_break_even_v1"):
            continue
        if owned and (module == "entry" or (intent["action"] == "open" and module != "add")):
            continue
        cond = step.get("condition") or {}
        aliases = step.get("targets") or (
            [intent["position_step"]] if intent.get("position_step") else []
        )
        positions = [
            facts.get(a, {}).get("position_id") or (spec.get("positions") or {}).get(a)
            for a in aliases
        ]
        members = [p for p in owned if p.id in positions]
        reference = step.get("trigger") or intent.get("position_step")
        binding = facts.get(reference, {})
        anchor = binding.get("anchor") or {}
        trigger_price = None
        if (
            cond.get("source") == "mt4_r_v1"
            and cond.get("threshold")
            and not binding.get("transferred_to")
            and anchor.get("open_price")
            and anchor.get("sl")
            and anchor.get("risk_sl", anchor["sl"])
            and any(p.id == binding.get("position_id") for p in owned)
        ):
            from .revisions import r_level

            try:
                stop = Decimal(anchor.get("risk_sl", anchor["sl"]))
                if stop > 0 and stop != Decimal(anchor["open_price"]):
                    trigger_price = format(r_level(anchor, Decimal(cond["threshold"])), "f")
            except (ArithmeticError, TypeError):
                pass
        deadline = {"entry": "entry_deadline", "add": "add_deadline"}.get(module)
        result.append(
            dict(
                rule_id=step.get("rule_id") or key,
                step_id=key,
                module=module,
                condition=cond,
                direction=anchor.get("order_type") or intent.get("order_type") or spec.get("side"),
                trigger_price=trigger_price,
                reference=reference,
                sl_policy=intent.get("sl_policy"),
                scope="group" if len(aliases) > 1 else "position" if aliases else "plan",
                action=intent["action"],
                targets=aliases,
                count=len(members),
                remaining=str(sum(Decimal(p.remaining_lots) for p in members)) if members else None,
                close_remaining=bool(intent.get("close_remaining")),
                lots=intent.get("lots"),
                fraction=intent.get("original_fraction"),
                deadline=spec.get(deadline) or spec.get("expires_at"),
                reason=evidence.get("reason"),
            )
        )
    return result


def decisions(w, row, spec, prep, enabled):
    """Describe possible user decisions. Writes still revalidate under the account lock."""
    actions = []
    phase = w["phase"]
    approved = bool(row.approved_version)
    blocked = phase in ("unknown", "reconcile")
    demo = w["controls_enabled"]

    def offer(name, reason=None, resolution=None):
        if not demo and name not in ("track", "review_result", "reconcile"):
            reason, resolution = "read_only", "view_account"
        actions.append(
            dict(
                action=name,
                available=not reason,
                reason=reason or phase,
                resolution=resolution or name,
                target=row.id,
            )
        )

    execution = (None, None) if enabled else ("account_disabled", "view_account")
    if blocked:
        execution = ("unresolved", "reconcile")
    elif w["candidate_version"] and approved:
        execution = ("candidate", "review")
    elif w["entry_cancelled"] and not w["positions"]:
        execution = ("cancelled", "reconcile")
    elif phase == "paused" and w["in_flight"]:
        execution = ("unresolved", "reconcile")
    primary = w["primary_action"]
    offer(primary, *(execution if primary in ("activate", "resume") else ()))
    if phase == "gap_review":
        offer("review_gap")
    if primary == "review_result":
        offer("archive")
        return actions
    if not approved:
        return actions
    if w["candidate_version"]:
        if primary != "review":
            offer("review")
        offer("withdraw", *(("unresolved", "reconcile") if blocked else ()))
    if row.state not in ("approved", "active", "paused_entries"):
        return actions
    if row.state == "paused_entries" and w["positions"] and primary != "resume":
        offer("resume", *execution)
    if not spec.get("split_entry"):
        if row.state != "paused_entries":
            offer("pause_risk")
        if prep and not w["entry_cancelled"] and (
            not w["positions"] or Decimal((w.get("touch_progress") or {}).get("pending", "0")) > 0
        ):
            offer("cancel_entry")
    if (
        row.state != "approved"
        and w["add_control"] != "stop_add"
        and any((s.get("condition") or {}).get("scale") for s in spec.get("steps", []))
    ):
        if w["add_control"] == "pause_add" or "pause_add" in w.get("add_rules", {}).values():
            gate = execution
            if row.state == "paused_entries":
                gate = ("paused", "resume")
            elif not w["add_deadline"] or w["as_of"] >= w["add_deadline"]:
                gate = ("expired", "adjust")
            elif w["freshness"] != "fresh":
                gate = ("stale", "reconcile")
            offer("resume_add", *gate)
        if not w["add_control"]:
            offer("pause_add")
        offer("stop_add")
    return actions


def mcp_view(data):
    """Preserve the workflow conclusion but never advertise mobile actions as tools."""
    if not isinstance(data, dict):
        return data
    data = dict(data)
    if "plans" in data:
        data["plans"] = [dict(row) for row in data["plans"]]
    for row in [data, *data.get("plans", [])]:
        w = row.get("workflow")
        if w:
            row["workflow"] = w = dict(w)
            w["controls_enabled"] = False
            w["actions"] = [
                a for a in w["actions"] if a["action"] in ("track", "reconcile", "review_result")
            ]
    return data


# Only availability failures can clear on a fresh supervision pass. Never
# infer resolution of an execution or protection incident from connectivity.
RECOVERABLE = {
    "BRIDGE_OFFLINE", "SNAPSHOT_STALE", "EA_ONLINE", "BROKER_ONLINE",
    "mt4_continuation", "trading_management", "CHECK_PENDING", "COMPLETE", "SNAPSHOT_ERRORS",
    "TARGET_UPDATE_PENDING", "QUOTE_STALE", "FX_QUOTE_STALE", "ANALYSIS_INPUT_PENDING", "EXECUTION_NOT_READY",
}


NORMAL_WAITS = {
    "MARKET_CLOSED", "OPENING_WAIT", "SPREAD_LIMIT", "PENDING_DISTANCE", "DEPENDENCY_PENDING", "PENDING_ENTRY",
}

GRACE_MS = 180_000


def touch_policy(spec):
    return (spec.get("entry_policy") or {}).get("mode") == "touch_v1"


def touch_progress(db, acct, plan):
    from .touch import progress

    return progress(db, acct, plan)


def touch_update(spec, facts, progress, started, at):
    """Meter the first missed boundary, never the lifetime of a GTC order."""
    from .candle_capture import capture_period

    entry = spec["steps"][0]
    evidence = facts.get(entry["id"], {}).get("touch") or {}
    evaluated = evidence.get("evaluated_at")
    update = dict(evaluated_at=evaluated, target=evidence.get("target"),
                  last_confirmed_at=(progress or {}).get("last_confirmed_at"))
    if evidence.get("triggered") or (progress or {}).get("triggered"):
        return update
    condition = entry.get("condition") or {}
    source = condition.get("signal") or condition.get("capture") or {}
    stop = entry.get("initial_stop_v1") or {}
    periods = [(source.get("timeframe"), source.get("calendar")),
               (stop.get("timeframe"), (entry.get("stop_source") or {}).get("calendar"))]
    baseline = evaluated or started
    for frame, calendar in periods:
        if not frame or not calendar or not baseline:
            continue
        due = capture_period(baseline, frame, calendar)[1]
        current, following = capture_period(at, frame, calendar)
        update["next_due_at"] = min(following, update.get("next_due_at", following))
        update["latest_due_at"] = max(current, update.get("latest_due_at", current))
        if due <= at:
            update["overdue_since"] = min(due, update.get("overdue_since", due))
    return update


def availability_phase(since, at):
    elapsed = at - since
    if elapsed >= GRACE_MS:
        # The grace period controls notification, never management responsibility.
        return "watching", "reconnecting", "track"
    return "watching", "recovering" if elapsed >= 30_000 else "unstable", "track"


def resolved_failures(commands, links):
    """Only follow explicit same-version replacement chains to a verified receipt."""
    by_id = {c.id: c for c in commands}
    resolved = set()
    for cmd in commands:
        if cmd.state != "succeeded" or not (cmd.result or {}).get("broker_verified"):
            continue
        while cmd.id in links:
            old = by_id.get(links[cmd.id])
            if (not old or old.id in resolved or old.version != cmd.version
                    or old.state not in {"rejected", "expired"}
                    or old.payload.get("action") != cmd.payload.get("action")):
                break
            resolved.add(old.id)
            cmd = old
    return resolved


def interruption(acct, at, spec, data, runtime, started):
    if spec.get("expires_at") and at >= spec["expires_at"]:
        return "MANAGEMENT_DUE"
    reason = data.get("reason")
    if reason and reason not in RECOVERABLE and reason not in NORMAL_WAITS:
        return reason
    if failures := blockers(acct, at):
        return next((r for r in failures if r not in RECOVERABLE), failures[0])
    if acct.snapshot.get("reconcile_next_snapshot"):
        return "SNAPSHOT_STALE"
    if runtime:
        return runtime
    checked = data.get("last_checked_at") or started
    if checked and at - checked >= FRESH_MS:
        return "CHECK_PENDING"
    if reason in RECOVERABLE:
        return reason


def read(db, acct, only=None, *, sample=None, plan_ids=None):
    from . import supervision
    from .references import bindings
    from .service import command_view

    query = select(m.Plan.id, m.Plan.account_id, m.Plan.version, m.Plan.approved_version, m.Plan.state).where(
        m.Plan.account_id == acct.id
    )
    query = (
        query.where(m.Plan.id == only)
        if only
        else query.where(m.Plan.state.not_in(("direct", "archived")))
    )
    if plan_ids is not None:
        query = query.where(m.Plan.id.in_(plan_ids))
    plans = {p.id: p for p in db.execute(query)}
    if not plans:
        return []
    ids = list(plans)

    def within(col, values):
        # psycopg sends one array parameter instead of thousands of bind slots.
        if db.get_bind().dialect.name == "postgresql" and values:
            return col == any_(values)
        return col.in_(values)

    controls = {
        x.plan_id: x
        for x in db.scalars(
            select(m.PlanControl).where(
                m.PlanControl.account_id == acct.id, within(m.PlanControl.plan_id, ids)
            )
        )
    }
    initial = m.Revision.__table__.alias("initial_revision")
    revs = {
        (r.plan_id, r.version): r
        for r in db.execute(
            select(m.Revision.plan_id, m.Revision.version, m.Revision.spec, m.Revision.digest,
                   m.Revision.approved_at, m.Revision.created_at, initial.c.created_at.label("plan_created_at"))
            .join(m.Plan, m.Plan.id == m.Revision.plan_id)
            .outerjoin(initial, (initial.c.plan_id == m.Plan.id)
                       & (initial.c.account_id == m.Plan.account_id) & (initial.c.version == 1))
            .where(
                m.Revision.account_id == acct.id,
                within(m.Revision.plan_id, ids),
                (m.Revision.version == m.Plan.version)
                | (m.Revision.version == m.Plan.approved_version),
            )
        )
        if r.version in (plans[r.plan_id].version, plans[r.plan_id].approved_version)
    }
    commands = defaultdict(list)
    for c in db.scalars(
        select(m.Command)
        .where(m.Command.account_id == acct.id, within(m.Command.plan_id, ids))
        .order_by(m.Command.updated_at, m.Command.id)
    ):
        commands[c.plan_id].append(c)
    links = defaultdict(dict)
    retry_plans = [pid for pid, cmds in commands.items()
                   if any(c.state in {"expired", "rejected"} for c in cmds)
                   and any(c.state == "succeeded" for c in cmds)]
    if retry_plans:
        for pid, cid, evidence in db.execute(select(m.RuleRun.plan_id, m.RuleRun.command_id, m.RuleRun.evidence)
                .where(m.RuleRun.account_id == acct.id, within(m.RuleRun.plan_id, retry_plans))):
            if prior := evidence.get("supersedes") or evidence.get("retry_of"):
                links[pid][cid] = prior
    facts = defaultdict(dict)
    for f in db.scalars(
        select(m.ConditionState)
        .join(m.Plan, m.Plan.id == m.ConditionState.plan_id)
        .where(
            within(m.ConditionState.plan_id, ids),
            m.ConditionState.version == m.Plan.approved_version,
        )
    ):
        if f.version == plans[f.plan_id].approved_version:
            facts[f.plan_id][f.step_id] = f.evidence
    owned = defaultdict(list)
    uncertain = set()
    prior_assignments = set()
    for pid, version, pos in db.execute(
        select(m.Assignment.plan_id, m.Assignment.version, m.Position)
        .join(m.Position, m.Position.id == m.Assignment.position_id)
        .where(
            m.Assignment.account_id == acct.id,
            m.Position.account_id == acct.id,
            within(m.Assignment.plan_id, ids),
            m.Assignment.ended_at.is_(None),
            m.Position.status != "closed",
        )
    ):
        owned[pid].append(pos)
        if version != plans[pid].approved_version:
            prior_assignments.add(pid)
        if pos.status != "open":
            uncertain.add(pid)
    pauses = {}
    paused = [pid for pid, p in plans.items() if p.state == "paused_entries" and owned[pid]]
    if paused:
        for pid, kind, data in db.execute(select(m.Event.plan_id, m.Event.kind, m.Event.payload)
                .where(m.Event.account_id == acct.id, within(m.Event.plan_id, paused),
                       m.Event.kind.in_(("plan_control", "management_blocked", "plan_applied", "plan_reactivated")))
                .order_by(m.Event.observed_at, m.Event.kind.desc())):
            if kind == "plan_control" and data.get("control") not in {"pause_risk", "pause_entries", "activate"}:
                continue
            pauses[pid] = (kind == "plan_control" and data.get("version") == plans[pid].approved_version
                           and data.get("control") in {"pause_risk", "pause_entries"})
    receipts = set()
    moved = [pid for pid, p in plans.items() if p.state == "transferred"]
    if moved:
        from sqlalchemy.orm import aliased
        successor = aliased(m.Assignment)
        receipts = set(db.execute(select(m.Assignment.plan_id, successor.plan_id, successor.position_id,
                                         successor.handoff_id)
            .join(successor, (successor.account_id == m.Assignment.account_id)
                  & (successor.position_id == m.Assignment.position_id)
                  & (successor.generation == m.Assignment.generation + 1)
                  & (successor.started_at == m.Assignment.ended_at))
            .where(m.Assignment.account_id == acct.id, within(m.Assignment.plan_id, moved))))
    ended = {}
    verified = {}
    settlement_tickets = {}
    outcomes = {}
    confirmed_ends = set()
    withdrawals = {}
    results = {}
    transfers = defaultdict(list)
    releases = defaultdict(list)
    # Some legacy plans emitted an expiry event on every tick. Only the latest
    # terminal result matters, but retain every transfer/release for lot totals.
    events = select(
        m.Event.plan_id, m.Event.occurred_at, m.Event.observed_at, m.Event.kind, m.Event.payload
    ).where(m.Event.account_id == acct.id, within(m.Event.plan_id, ids))
    lifecycle = m.Event.kind.in_(("plan_completed", "plan_expired", "plan_stopped"))
    latest = select(m.Event.plan_id, func.max(m.Event.observed_at)).where(
        m.Event.account_id == acct.id, within(m.Event.plan_id, ids), lifecycle
    ).group_by(m.Event.plan_id)
    events = events.where(
        m.Event.kind.in_(("position_transferred", "management_released"))
        | (lifecycle & tuple_(m.Event.plan_id, m.Event.observed_at).in_(latest))
    ).order_by(m.Event.observed_at, m.Event.id)
    for pid, stamp, seen, kind, payload in db.execute(events):
        if kind == "position_transferred":
            transfers[pid].append(payload or {})
        elif kind == "management_released":
            releases[pid].extend((payload or {}).get("items") or [])
        approved_revision = revs.get((pid, plans[pid].approved_version))
        if approved_revision and approved_revision.approved_at and seen < approved_revision.approved_at:
            continue
        payload = payload or {}
        plan = plans[pid]
        if plan.approved_version and (
            (plan.state == "transferred" and kind == "position_transferred"
             and payload.get("to_plan") not in (None, pid) and payload.get("handoff_id")
             and (pid, payload["to_plan"], payload.get("position_id"), payload["handoff_id"]) in receipts)
            or (plan.state == "released" and kind == "management_released" and payload.get("items")
                and payload.get("plan_id") == pid and approved_revision and payload.get("digest") == approved_revision.digest
                and payload.get("version") == plan.version and (plan.version == plan.approved_version or
                    (pid in controls and plan.version in (controls[pid].facts.get("withdrawn"), controls[pid].facts.get("scope_version")))))
            or (plan.state == "expired" and kind == "plan_expired" and (
                (payload.get("reason") == "user_stopped" and payload.get("version") == plan.approved_version)
                or (payload.get("reason") == "user_cancelled" and payload.get("entry_cancelled"))))
        ):
            confirmed_ends.add(pid)
        settlement_tickets[pid] = (payload or {}).get("ticket")
        verified[pid] = kind == "plan_completed" and bool(
            (payload or {}).get("ticket") or (payload or {}).get("reason") == "POSITION_CLOSED"
            or ((payload or {}).get("reason") == "verified_flat" and payload.get("positions"))
        )
        if kind != "plan_stopped":
            results[pid] = outcome_code(kind, payload or {})
            if results[pid] == "withdrawn":
                withdrawals[pid] = payload or {}
        if kind == "plan_expired" and (payload or {}).get("reason") in (
            "user_stopped",
            "user_cancelled",
            "entry_refused",
        ):
            outcomes[pid] = payload["reason"]
        ended[pid] = max(ended.get(pid, 0), stamp or seen)
    keys = [
        f"{prefix}:{p.id}:{p.approved_version}"
        for prefix in ("supervision", "entry-preparation")
        for p in plans.values()
        if p.approved_version
    ]
    from ..terminal_capacity import plan_backlogs
    backlog = plan_backlogs(db, [r.spec for r in revs.values() if r.approved_at])
    issue_key = "oms.issues." + acct.id
    gap_key = "oms.watch_gaps." + acct.id
    from ..runtime_health import key as health_key
    inspection_key = health_key("oms_inspection")
    keys.extend([issue_key, gap_key, inspection_key])
    prefs = dict(
        db.execute(
            select(Preference.key, Preference.value).where(within(Preference.key, keys))
        ).all()
    )
    issues = {pid: i["id"] for i in prefs.get(issue_key, {}).values() if i.get("notice")
              for pid in i.get("plans", [i["plan"]])}
    snap = acct.snapshot or {}
    orders = {o["ticket"]: o for o in snap.get("orders", [])}
    health = {}
    at = sample if sample is not None else now_ms()
    fresh = bool(
        snap.get("complete")
        and not snap.get("reconcile_next_snapshot")
        and 0 <= at - (snap.get("captured_at") or 0) < FRESH_MS
    )
    rows = []
    for pid, p in plans.items():
        rev = revs[pid, p.version]
        approved = revs.get((pid, p.approved_version))
        spec = (approved or rev).spec
        touch = bool(approved and touch_policy(spec))
        progress = touch_progress(db, acct, p) if touch else None
        if progress and progress.get("last_confirmed_at"):
            progress = dict(progress, verified_at=progress["last_confirmed_at"])
        parts = (progress or {}).get("orders", [])
        statuses = {part["status"] for part in parts}
        cmds = commands[pid]
        current = [c for c in cmds if c.version == p.approved_version or c.state in ACTIVE]
        resolved = resolved_failures(current, links[pid]) if pid in links else set()
        # Unsent, time-limited dispatches are re-evaluated by the GTC engine.
        # A dispatched command without a result must always remain visible.
        if touch:
            cancelled_tickets = {part.get("ticket") for part in parts if part["status"]=="cancelled" and part.get("ticket")}
            for cmd in current:
                if (cmd.state in {"expired","rejected"} and cmd.payload.get("ticket") in cancelled_tickets
                    and (cmd.payload.get("action")=="cancel" or cmd.payload.get("gtc") and cmd.payload.get("action")=="modify")):
                    resolved.add(cmd.id)
            rejected = {part.get("command_id") for part in parts if part["status"] == "rejected"}
            triggered = progress and progress["triggered"] and statuses.intersection({"position", "closed"})
            for cmd in current:
                if cmd.payload.get("action") != "open" or not cmd.payload.get("gtc"):
                    continue
                if cmd.state == "expired" and cmd.generation is None:
                    resolved.add(cmd.id)
                elif triggered and cmd.state == "rejected" and cmd.id in rejected:
                    resolved.add(cmd.id)
        states = [c.state for c in current if c.id not in resolved and not (
            pid in confirmed_ends and p.state == "expired" and c.state == "rejected"
            and c.generation is None and (c.result or {}).get("reason") == "ENTRIES_PAUSED"
        )]
        tickets = {
            ((c.result or {}).get("order") or {}).get("ticket")
            for c in cmds
            if c.payload.get("action") == "open"
        }
        tickets.update(part["ticket"] for part in parts if part.get("ticket") and part["status"] == "pending")
        pending = [
            orders[t] for t in tickets if t in orders and orders[t].get("status") == "pending"
        ]
        positions = owned[pid]
        protected = sum(
            1 for pos in positions if Decimal(orders.get(pos.ticket, {}).get("sl") or 0) > 0
        )
        conflict = bool(
            positions
            and fresh
            and (
                protected != len(positions)
                or any(orders.get(pos.ticket, {}).get("status") != "position"
                       or Decimal(orders[pos.ticket]["lots"]) != Decimal(pos.remaining_lots) for pos in positions)
                or any(pos.ticket in (snap.get("protection_conflicts") or {}) for pos in positions)
            )
        )
        conflict |= pid in uncertain or (p.state == "completed" and (settlement_tickets.get(pid) in orders or bool(tickets.intersection(orders))))
        if touch:
            if "unknown" in statuses:
                states.append("unknown")
            if "active" in statuses and not any(state in ACTIVE for state in states):
                states.append("accepted")
            if "rejected" in statuses and not progress["triggered"]:
                conflict = True
            if p.state in END and statuses.intersection({"pending", "active", "unknown"}):
                conflict = True
            if p.state in {"completed", "expired"} and "position" in statuses:
                conflict = True
            if any(Decimal(o.get("sl") or 0) <= 0 or o.get("gtc") is not True or
                   o.get("expiration") or o["ticket"] in (snap.get("protection_conflicts") or {})
                   for o in pending):
                conflict = True
            if any(pos.ticket in (snap.get("protection_conflicts") or {})
                   or (pos.ticket in orders and Decimal(orders[pos.ticket].get("sl") or 0) <= 0)
                   for pos in positions):
                conflict = True
            if fresh:
                owned_tickets = {pos.ticket for pos in positions}
                handed_off = {item.get("ticket") for item in transfers[pid] + releases[pid]}
                for part in parts:
                    ticket = part.get("ticket")
                    if part["status"] == "position" and ticket not in owned_tickets | handed_off:
                        conflict = True
                    if part["status"] == "pending" and orders.get(ticket, {}).get("status") != "pending":
                        conflict = True
            if pid in prior_assignments:
                conflict = True
        control = controls.get(pid)
        flags = control.facts if control else {}
        discarded = flags.get("withdrawn") == p.version or flags.get("scope_version") == p.version
        if discarded:
            from types import SimpleNamespace

            visible = SimpleNamespace(
                id=pid,
                state=p.state,
                version=p.approved_version,
                approved_version=p.approved_version,
            )
            rev = approved
        else:
            visible = p
        withdrawal = withdrawal_reason(
            withdrawals[pid], facts[pid].values(), flags, p.approved_version
        ) if results.get(pid) == "withdrawn" else None
        cancelled = p.state == "expired" and withdrawal == "manual" and bool(p.approved_version)
        if cancelled:
            results[pid] = "user_cancelled"
        scoped = touch and flags.get("scope_parent") == p.approved_version and flags.get("scope_version")
        if scoped:
            from .schemas import PlanSpec
            from .touch import expand
            projected = expand(db, p, PlanSpec.model_validate(spec))
            spec = projected.model_dump(mode="json", exclude_none=True)
            confirmed = {cmd.step_id for cmd in current if cmd.state == "succeeded"
                         and (cmd.result or {}).get("broker_verified") and cmd.payload.get("action") == "modify"}
            spec["steps"] = [s for s in spec["steps"] if s["module"] == "entry" or
                             (s["id"] not in confirmed and not facts[pid].get(s["id"], {}).get("consumed"))]
        classification = facts[pid]
        complete_fill_verified = False
        reliable = bool(fresh and snap.get("ea_online") and snap.get("broker_online")
                        and not snap.get("errors") and len(orders) == len(snap.get("orders", [])))
        # A historical gap cannot invalidate a subsequently verified complete fill.
        # Keep the original evidence available to the timeline and supervisor.
        if touch and positions and reliable and not conflict and not pending:
            first = spec["steps"][0]["id"]
            evidence = classification.get(first, {})
            if (evidence.get("reason") == "CAPTURE_EVIDENCE_GAP"
                    and evidence.get("status") == "needs_review"
                    and progress["triggered"] and statuses == {"position"}
                    and Decimal(progress["filled"]) == Decimal(progress["planned"])
                    and not progress.get("awaiting_snapshot")
                    and len(parts) == len(owned_tickets) == progress["parts"]
                    and {part.get("ticket") for part in parts} == owned_tickets
                    and not any(state in ACTIVE or state in {"unknown", "rejected", "failed"} for state in states)
                    and touch_stops(db, acct, p, current, positions, orders, scoped=scoped)):
                complete_fill_verified = True
                classification = {**classification, first: dict(evidence, status=None)}
        group, phase, action = classify(
            visible, spec, states, classification.values(), positions, pending, conflict,
            verified=verified.get(pid, False), manual_pause=pauses.get(pid, False),
            settled=(pid in confirmed_ends or cancelled) and (p.state != "expired" or not tickets.intersection(orders)),
        )
        if touch and positions and not has_management(spec) and phase in {"unmanaged", "pending"}:
            if touch_stops(db, acct, p, current, positions, orders, scoped=scoped):
                group, phase, action = "watching", "fixed_stop", "track"
            elif fresh:
                group, phase, action = "processing", "reconcile", "reconcile"
        elif (phase == "unmanaged" and pid not in prior_assignments
              and confirmed_fixed_stop(p, spec, current, positions, orders)):
            group, phase, action = "watching", "fixed_stop", "track"
        if phase == "expired" and pid in outcomes:
            phase = outcomes[pid]
        data = prefs.get(f"supervision:{pid}:{p.approved_version}", {})
        update = (touch_update(spec, facts[pid], progress, approved.approved_at or approved.created_at, at)
                  if touch else None)
        gap = prefs.get(gap_key, {}).get(pid)
        if gap and (gap["id"] == flags.get("reviewed_gap") or gap["version"] != p.approved_version):
            gap = None
        # Older inspectors persisted a normal broker wait as an incident.
        if gap and gap["reason"] == "PENDING_ENTRY":
            gap = None
        check = data
        interruption_reason = None
        since = gap["since"] if gap else at
        paused_managed = phase == "paused_managed"
        if (p.state == "active" or paused_managed) and approved:
            sources = tuple(sorted((b["composite_id"], b["revision_id"]) for b in bindings(spec)))
            if sources not in health:
                health[sources] = supervision.unavailable(db, spec, acct.id)
            if data.get("reason") == "QUOTE_STALE" or (
                touch and data.get("reason") in {"FX_QUOTE_STALE", "ANALYSIS_INPUT_PENDING"}
            ):
                from .broker_sessions import status
                from .session_exceptions import closure
                symbols = {step["intent"]["symbol"] for step in spec["steps"]}
                if symbols and all((status(acct, symbol, at) or {}).get("phase") == "closed"
                                   or closure(db, acct, symbol, at) for symbol in symbols):
                    check = dict(data, reason="MARKET_CLOSED")
            if check.get("reason") != "MARKET_CLOSED" and data.get("reason") and any(
                f.get("quality_reason") == data["reason"] and f.get("next_check") and not f.get("quality_review")
                for f in facts[pid].values()
            ):
                check = dict(data, reason="ANALYSIS_INPUT_PENDING")
            interruption_reason = interruption(acct, at, spec, check, health[sources],
                                               approved.approved_at or approved.created_at)
            if (touch and not interruption_reason and update.get("overdue_since")
                    and check.get("reason") not in {"MARKET_CLOSED", "OPENING_WAIT"}):
                interruption_reason = "TARGET_UPDATE_PENDING"
            if phase == "observing" and spec.get("entry_deadline") and at >= spec["entry_deadline"]:
                interruption_reason = "ENTRY_DEADLINE"
            if interruption_reason and group == "watching":
                if interruption_reason in RECOVERABLE and (not gap or gap["reason"] in RECOVERABLE):
                    if not gap:
                        # A delayed first inspection must not restart the grace period.
                        stamps = [acct.observed_at, snap.get("captured_at"),
                                  data.get("last_checked_at") or approved.approved_at or approved.created_at]
                        inspection = prefs.get(inspection_key) or {}
                        since = min([at] + [stamp + FRESH_MS for stamp in stamps if stamp])
                        if sample is None and (not inspection.get("last_success_at") or
                                at - inspection["last_success_at"] >= inspection.get("stale_after_ms", GRACE_MS)):
                            since = min(since, at - GRACE_MS)
                    if interruption_reason == "TARGET_UPDATE_PENDING":
                        since = min(since, update["overdue_since"])
                    group, phase, action = availability_phase(since, at)
                else:
                    group, phase, action = "processing", "interrupted", "track"
        if not interruption_reason and gap and gap["reason"] in RECOVERABLE and group in ("watching", "ended"):
            # pending_entry.manage records this only after matching the broker order.
            matched_pending = (
                data.get("reason") == "PENDING_ENTRY" and fresh and phase == "pending" and not positions
                and gap.get("recovered_at") and (data.get("last_checked_at") or 0) > gap["recovered_at"]
            )
            evaluated = data.get("last_evaluated_at") or 0
            if touch:
                evaluated = max(evaluated, update.get("evaluated_at") or 0)
            if group == "ended" or matched_pending or (gap.get("recovered_at") and
                                                       evaluated > gap["recovered_at"] and
                                                       fresh and not any(s in ACTIVE for s in states)):
                gap = None
            elif not (gap["reason"] == "QUOTE_STALE" and check.get("reason") == "MARKET_CLOSED"):
                # Keep a quote gap through confirmed closure until a fresh evaluation.
                group, phase, action = availability_phase(since, at)
                if phase != "reconnecting":
                    phase = "recovering"

        if (gap and gap["reason"] == "BROKER_ACTION_BLOCKED" and phase == "managed"
                and pid not in prior_assignments and not interruption_reason and fresh and gap.get("recovered_at")
                and (data.get("last_evaluated_at") or 0) > gap["recovered_at"]
                and confirmed_prior_protection(db, acct, p, spec, current, facts[pid], positions, orders, gap["since"])):
            gap = None
        if (complete_fill_verified and gap and gap["reason"] == "CAPTURE_EVIDENCE_GAP"
                and phase in {"fixed_stop", "managed"} and not interruption_reason
                and gap.get("recovered_at") and (data.get("last_evaluated_at") or 0) > gap["recovered_at"]):
            gap = None
        if gap and gap["reason"] not in RECOVERABLE and group in ("watching", "ended"):
            group, phase, action = "processing", "gap_review", "track"
        if touch:
            update["failure_reason"] = interruption_reason or (gap and gap["reason"])
        terminal = p.state in END
        prep = prefs.get(f"entry-preparation:{pid}:{p.approved_version}")
        running = p.state in ("active", "expiring") or (
            p.state == "paused_entries" and bool(positions)
        )
        confirmed_closes = [
            {"lots": (c.result or {}).get("closed_lots") or c.payload.get("lots")}
            for c in cmds
            if c.state == "succeeded"
            and c.payload.get("action") == "close"
            and (c.result or {}).get("broker_verified")
        ]
        from .quality_watch import describe
        quality = None
        if phase in ("quality_review","observing") or terminal:
            quality=next((describe(f) for f in facts[pid].values() if f.get("quality_reason")),None)
        if p.state=="draft":
            for step in spec.get("steps",[]):
                signal=(step.get("condition") or {}).get("signal") or {}
                stamp=signal.get("quality") or {}
                if stamp.get("policy")=="unverified":
                    quality=describe({"quality_bar":stamp.get("bar_start"),"quality_reason":stamp.get("reason") or "QUALITY_UNVERIFIED","quality_review":True})
        pressure = next((backlog[b["mapping_id"]] for b in bindings(spec)
                         if b.get("mapping_id") in backlog), None) if running and backlog else None
        fields = ("ticket", "symbol", "order_type", "status", "lots", "open_price",
                  "sl", "tp", "profit", "swap", "commission")
        selected = {pos.ticket for pos in positions} | {o["ticket"] for o in pending}
        wf = dict(
            watch_protection=flags.get("watch_protection_version") == p.approved_version and bool(p.approved_version),
            watch_grant=bool(touch and prep and prep.get("watch_v1")),
            watch_verified_at=snap.get("captured_at"),
            watch_reliable=reliable and not conflict,
            watch_orders=[{key: orders[t].get(key) for key in fields}
                          for t in sorted(selected) if t in orders],
            **({"minute_backlog": pressure} if pressure else {}),
            **({"quality":quality} if quality else {}),
            **({"touch_progress": progress, "touch_update": update, "reconnecting": phase == "reconnecting"} if touch else {}),
            account_id=acct.id,
            plan_id=pid,
            group=group,
            outcome_code=results.get(pid) if terminal else None,
            withdrawal_reason=withdrawal if terminal else None,
            transfer_targets=sorted({t["to_plan"] for t in transfers[pid] if t.get("to_plan")})
            if terminal and results.get(pid) == "transferred" else [],
            position_conflict=conflict,
            managing=bool(running and positions and has_management(spec)),
            phase=phase,
            primary_action=action,
            issue_id=issues.get(pid),
            protection=dict(confirmed=protected if fresh else None, total=len(positions)),
            risk=risk_view(acct, at, fresh, spec, positions, pending),
            pending_lots=known_lots(pending) if fresh else None,
            confirmed_close_lots=known_lots(confirmed_closes),
            transferred_lots=known_lots(transfers[pid]),
            released_lots=known_lots(releases[pid]),
            in_flight_lots=known_lots([c.payload for c in current if c.state in ACTIVE]),
            control_seq=controls[pid].sequence if pid in controls else 0,
            watch_gap=gap,
            interruption=interruption_reason,
            interruption_since=since if interruption_reason else None,
            reason_code=interruption_reason or check.get("reason") or phase,
            as_of=at,
            running=running,
            version=p.version,
            approved_version=p.approved_version,
            active_version=p.approved_version if running else None,
            candidate_version=p.version
            if not discarded and p.version != p.approved_version
            else None,
            add_control=flags.get("add"),
            add_rules=flags.get("add_rules", {}),
            entry_cancelled=flags.get("cancel_entry") == p.approved_version
            and bool(p.approved_version) and not (
                touch and "pending" in statuses and any(
                    f.get("reason")=="CANCEL_FAILED" for f in facts[pid].values()
                )
            ),
            controls_enabled=workflow_allowed(acct, touch_policy(spec)) or (touch and acct.identity.get("environment") == "live"),
            created_at=rev.plan_created_at,
            ended_at=ended.get(pid) if terminal else None,
            outcome=(outcomes.get(pid) or p.state) if terminal else None,
            next=upcoming(spec, facts[pid], positions, {
                c.step_id for c in current if c.version == p.approved_version and verified_stop(c)
            }) if not terminal else [],
            positions=len(positions),
            remaining=str(sum(Decimal(x.remaining_lots) for x in positions)) if positions else None,
            pending=len(pending),
            in_flight=[c.id for c in current if c.state in ACTIVE],
            protected=protected if fresh else None,
            risk_limit=spec.get("max_account_risk_usd"),
            freshness="fresh" if fresh else "stale",
            last_checked_at=data.get("last_checked_at"),
            last_evaluated_at=data.get("last_evaluated_at"),
            input_at=data.get("input_at"),
            next_check_at=min(
                (
                    f["next_check"]
                    for f in facts[pid].values()
                    if f.get("next_check") and f["next_check"] > at
                ),
                default=None,
            ),
            entry_deadline=spec.get("entry_deadline"),
            add_deadline=spec.get("add_deadline"),
            management_deadline=spec.get("expires_at"),
            management_end=spec.get("management_end", "fixed"),
        )
        wf["actions"] = decisions(wf, visible, spec, prep, acct.enabled and (not touch or workflow_allowed(acct, True)))
        rows.append(
            dict(
                id=pid,
                account_id=acct.id,
                version=p.version,
                state=p.state,
                approved_version=p.approved_version,
                spec=rev.spec,
                digest=rev.digest,
                approved_spec=approved.spec if approved else None,
                entry_summary=summary(rev.spec),
                approved_entry_summary=summary(spec) if approved else None,
                entry_preparation=prep,
                conditions=[
                    dict(step_id=k, version=p.approved_version, evidence=v)
                    for k, v in facts[pid].items()
                ],
                commands=[command_view(c) for c in current],
                workflow=wf,
            )
        )
    return rows


def page(db, acct, *, limit=20, cursor=None, group=None):
    rows = read(db, acct)
    counts = {k: 0 for k in GROUPS}

    def priority(row):
        w = row["workflow"]
        if w["group"] == "ended":
            return (2, -(w["ended_at"] or 0), row["id"])
        rank = 0 if w["phase"] in ("unknown", "reconcile", "interrupted", "gap_review", "renewal") else 1
        return (
            rank,
            min(
                (n["deadline"] for n in w["next"] if n.get("deadline")),
                default=w["management_deadline"] or 2**63,
            ),
            row["id"],
        )

    groups = {k: [] for k in GROUPS}
    for row in rows:
        groups[row["workflow"]["group"]].append(row)
    for k, items in groups.items():
        counts[k] = len(items)
        items.sort(key=priority)
    if group is not None and group not in groups:
        fail("INVALID_ARGUMENT", "未知计划分组")
    # Reserve one row per nonempty section even when the first group fills a page.
    selected = [groups[group]] if group else list(groups.values())
    ordered = [items[0] for items in selected if items] + [
        r for items in selected for r in items[1:]
    ]
    def snapshot(scope, items):
        return digest([acct.id, scope, [
            (r["id"], r["version"], r["workflow"]["control_seq"], r["workflow"]["phase"],
             r["workflow"]["group"], priority(r))
            for r in items
        ]])

    key = snapshot(group, ordered)
    offset = 0
    if cursor:
        mark, _, n = cursor.partition(".")
        if mark != key or not n.isascii() or not n.isdigit() or len(n) > 9 or int(n) > len(ordered):
            fail("CURSOR_CHANGED", "计划列表已变化，请刷新")
        offset = int(n)
    end = offset + limit
    group_cursors = {}
    if group is None:
        for name, items in groups.items():
            seen = sum(r["workflow"]["group"] == name for r in ordered[:end])
            if seen < len(items):
                group_cursors[name] = f"{snapshot(name, items)}.{seen}"
    return dict(
        account_id=acct.id,
        plans=ordered[offset:end],
        page=dict(
            counts=counts,
            group_cursors=group_cursors,
            plans_total=len(ordered),
            watching_total=counts["watching"],
            snapshot=key,
            cursor=f"{key}.{end}" if end < len(ordered) else None,
        ),
    )
