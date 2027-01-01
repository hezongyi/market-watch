"""Deterministic approved steps. Account locks serialize simultaneous exits."""

from decimal import Decimal

from pydantic import ValidationError
from sqlalchemy import func, select

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from .conditions import crossing
from .domain import blockers, fail, order_hash, verified_stop
from .exits import fractional_lots
from .market_basis import level_quote
from .order_target import entry_command
from .schemas import PlanSpec, SubmitCommand
from .service import event
from .supervision import record


def position_origin(db, acct, plan_id, version, step_id, *, filled=True):
    state = db.get(m.ConditionState, (plan_id, version, step_id))
    if state and state.evidence.get("anchor"):
        return state.evidence["anchor"]
    entry = entry_command(db, plan_id, version, step_id)
    if not entry or entry.state != "succeeded" or not (entry.result or {}).get("order"):
        fail("DEPENDENCY_PENDING", "Original entry has no confirmed broker quantity")
    return filled_order(db, acct, entry) if filled else entry.result["order"]


def remaining_position(db, plan_id, version, original, *, single_entry=False):
    ticket, expected_lots = original["ticket"], Decimal(original["lots"])
    # Walk only explicit broker-confirmed relationships. Never infer from comments.
    revision = db.get(m.Revision, (plan_id, version))
    version_filter = m.Command.version == version
    if revision and revision.spec.get("schema_version") == 2:
        version_filter = m.Command.version <= version
    related = list(db.scalars(select(m.Command).where(m.Command.plan_id == plan_id,
                          version_filter, m.Command.state == "succeeded").order_by(m.Command.updated_at, m.Command.id)))
    consumed = set()
    while True:
        # MT4 may retain the ticket after several partial closes. Follow each
        # receipt once, using the confirmed remainder quantity to order a chain
        # even when two receipt timestamps have the same millisecond.
        candidates = [c for c in related if c.id not in consumed and
                      c.payload["action"] == "close" and c.payload.get("ticket") == ticket]
        close = next((c for c in candidates if
                      Decimal((c.result or {}).get("closed_lots", c.payload["lots"])) == expected_lots or
                      ((c.result or {}).get("remaining_order") and
                       Decimal(c.result["remaining_order"]["lots"]) == expected_lots -
                       Decimal(c.result.get("closed_lots", c.payload["lots"])))), None)
        if not close:
            if candidates:
                fail("TICKET_RELATION_UNKNOWN", "Close receipts do not form a verified quantity chain")
            break
        consumed.add(close.id)
        result = close.result or {}
        expected_lots -= Decimal(result.get("closed_lots", close.payload["lots"]))
        if expected_lots <= 0:
            fail("POSITION_CLOSED", "Original position has been fully consumed")
        if not result.get("remaining_ticket") or not result.get("remaining_order"):
            fail("TICKET_RELATION_UNKNOWN", "Partial-close remainder requires broker-confirmed linkage")
        ticket = result["remaining_ticket"]
        remainder = result["remaining_order"]
        if (ticket != remainder["ticket"] or remainder["symbol"] != original["symbol"]
                or remainder["order_type"] != original["order_type"].split("_")[0]
                or Decimal(remainder["lots"]) != expected_lots):
            fail("TICKET_RELATION_UNKNOWN", "Inconsistent broker-confirmed remainder")
    if single_entry and any(c.payload["action"] == "close" and c.id not in consumed for c in related):
        fail("TICKET_RELATION_UNKNOWN", "Unlinked close receipt in the original position chain")
    return ticket, expected_lots, related


def resolve_position(db, acct, plan_id, version, intent):
    payload = intent.model_dump(mode="json", exclude_unset=True)
    if not intent.position_step:
        return payload
    if acct.snapshot.get("reconcile_next_snapshot"):
        fail("DEPENDENCY_PENDING", "等待券商快照核对上一笔指令")
    original = position_origin(db, acct, plan_id, version, intent.position_step, filled=False)
    state = db.get(m.ConditionState, (plan_id, version, intent.position_step))
    if state and (state.evidence.get("handoff_id") or state.evidence.get("position_id")):
        from .handoff import verified_order
        from .revisions import owner

        pos = db.get(m.Position, state.evidence["position_id"])
        grant = owner(db, acct, pos.id)
        if not grant or grant.plan_id != plan_id or grant.version != version:
            fail("MANAGEMENT_CONFLICT", "管理权已转交")
        baseline = verified_order(db, acct, pos)
        ticket, expected_lots, related = pos.ticket, Decimal(pos.remaining_lots), []
    else:
        baseline = original
        ticket, expected_lots, related = remaining_position(db, plan_id, version, original)
    order = next((o for o in acct.snapshot.get("orders", []) if o["ticket"] == ticket), None)
    statuses = {"pending"} if intent.action == "cancel" else (
        {"pending", "position"} if intent.action == "modify" else {"position"})
    if not order:
        from .reconciliation import broker_review

        facts = broker_review(acct, related)
        if ticket not in facts["unmatched_tickets"] and any(o["ticket"] == ticket for o in facts["history"]):
            fail("POSITION_CLOSED", "Broker history confirms the original position is closed")
    if not order or order["status"] not in statuses:
        fail("DEPENDENCY_PENDING", "Entry has not filled or its live position is not synchronized")
    if Decimal(order["lots"]) != expected_lots:
        if acct.snapshot.get("reconcile_next_snapshot"):
            fail("DEPENDENCY_PENDING", "Waiting for broker snapshot after receipt")
        fail("MANUAL_POSITION_CONFLICT", "Manual position change conflicts with original shares; no replacement entry")
    expected = baseline
    for cmd in related:
        if cmd.payload.get("ticket") == ticket and cmd.payload["action"] == "modify" and (cmd.result or {}).get("order"):
            expected = cmd.result["order"]
        if (cmd.result or {}).get("remaining_ticket") == ticket:
            expected = cmd.result["remaining_order"]
    if expected["status"] == "pending" and order["status"] == "position":
        from .reconciliation import matches

        entry = entry_command(db, plan_id, version, intent.position_step)
        if not entry or not matches(original, order, command_id=entry.id):
            fail("DEPENDENCY_PENDING", "挂单成交缺少原指令的券商标记，等待核对")
    if (order["symbol"] != original["symbol"] or order["order_type"] not in
            {original["order_type"], original["order_type"].split("_")[0]}):
        fail("MANUAL_POSITION_CONFLICT", "Position identity changed")
    if (order["order_type"] == expected["order_type"] and
            (order.get("open_time") or order["broker_time"]) != (expected.get("open_time") or expected["broker_time"])):
        fail("MANUAL_POSITION_CONFLICT", "Ticket opening identity changed")
    if any(Decimal(order[k]) != Decimal(expected[k]) for k in ("sl", "tp")):
        if acct.snapshot.get("reconcile_next_snapshot"):
            fail("DEPENDENCY_PENDING", "Waiting for broker snapshot after receipt")
        fail("MANUAL_POSITION_CONFLICT", "Protection changed outside this approved management chain")
    if (intent.action == "modify" and intent.tp is not None and intent.sl is None and intent.price is None
            and Decimal(intent.tp) == Decimal(order["tp"])):
        fail("ALREADY_PROTECTED", "券商止盈已与目标一致")
    if intent.sl_policy == "entry_break_even_v1":
        payload["sl"] = position_origin(db, acct, plan_id, version, intent.position_step)["open_price"]
    if intent.sl_policy == "entry_break_even_v1" or (
            intent.action == "modify" and intent.sl is not None
            and db.get(m.Revision, (plan_id, version)).spec.get("schema_version") == 2):
        direction = 1 if order["order_type"] == "buy" else -1
        if Decimal(order["sl"]) > 0 and direction * (Decimal(payload["sl"]) - Decimal(order["sl"])) <= 0:
            fail("ALREADY_PROTECTED", "已有止损优于或等于目标保护价")
    payload.pop("sl_policy", None)
    payload.pop("position_step", None)
    fraction = payload.pop("original_fraction", None)
    remaining = payload.pop("close_remaining", False)
    payload.pop("small_share_policy", None)
    payload.update(ticket=ticket, expected_order_hash=order_hash(order))
    if remaining:
        payload["lots"] = order["lots"]
    elif fraction is not None:
        rule = next(r for r in acct.snapshot["instruments"] if r["symbol"] == intent.symbol)
        payload["lots"] = str(fractional_lots(Decimal(original["lots"]), expected_lots, intent, rule))
    return payload


def filled_order(db, acct, entry):
    order = entry.result["order"]
    if order["status"] == "position":
        return order
    fact = db.scalar(select(m.Event).where(m.Event.account_id == acct.id, m.Event.source_key == "fill:" + entry.id))
    if not fact:
        fail("DEPENDENCY_PENDING", "Pending entry has no confirmed fill")
    return fact.payload["order"]


def expiry_actions(db, acct, plan, spec, *, entry_closed, ended, capture):
    """None stops this plan's tick. Otherwise only listed expiry steps are eligible."""
    pending_expiry = []
    if entry_closed and not capture:
        failed_expiry = False
        for expiry in (s for s in spec.steps if s.condition.kind == "expiry"):
            command = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
                m.Command.version == plan.approved_version, m.Command.step_id == expiry.id))
            skip_key = f"expiry:{plan.id}:{plan.approved_version}:{expiry.id}"
            if command and command.state in {"rejected", "expired"}:
                plan.state = "stopped"
                failed_expiry = True
                event(db, acct, "management_blocked", {"reason": "expiry_cancellation_failed",
                      "command_id": command.id, "unresolved_pending_order": True}, plan_id=plan.id)
                break
            if command or db.scalar(select(m.Event.id).where(m.Event.account_id == acct.id, m.Event.source_key == skip_key)):
                continue
            ref = expiry.intent.position_step
            entry = entry_command(db, plan.id, plan.approved_version, ref) if ref else None
            target = expiry.intent.ticket or ((entry.result or {}).get("order") or {}).get("ticket") if entry else expiry.intent.ticket
            live = next((o for o in acct.snapshot["orders"] if o["ticket"] == target), None)
            terminal_history = any(o["ticket"] == target and o["status"] in {"cancelled", "closed"}
                                   for o in acct.snapshot.get("history", []))
            if (not live and terminal_history) or (entry is None and ref) or (entry and entry.state in {"rejected", "expired"}) or (live and live["status"] != "pending"):
                event(db, acct, "expiry_cancel_skipped", {"step_id": expiry.id,
                      "reason": "entry_not_pending", "existing_position_unchanged": True}, plan_id=plan.id, key=skip_key)
                continue
            if not live and ended:
                plan.state = "stopped"
                event(db, acct, "management_blocked", {"reason": "expiry_ticket_unverified",
                      "step_id": expiry.id, "ticket": target}, plan_id=plan.id)
                failed_expiry = True
                break
            pending_expiry.append(expiry)
        if failed_expiry:
            return None
        if ended and not pending_expiry:
            newly_expired = plan.state != "expired"
            plan.state = "expired"
            from .reconciliation import broker_review

            if newly_expired:
                commands = db.scalars(select(m.Command).where(m.Command.plan_id == plan.id,
                                                               m.Command.version == plan.approved_version)).all()
                facts = broker_review(acct, commands)
                event(db, acct, "plan_expired", {"existing_positions_unchanged": True,
                      "broker_orders_at_deadline": facts["orders"], "unmatched_tickets": facts["unmatched_tickets"],
                      "history_truncated": facts["history_truncated"]}, plan_id=plan.id)
            return None
        if ended and pending_expiry:
            plan.state = "expiring"
    return pending_expiry


def _bound_position(db, plan, spec, alias):
    if not alias:
        return None
    if alias in spec.positions:
        return spec.positions[alias]
    state = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
    if state and state.evidence.get("position_id"):
        return state.evidence["position_id"]
    return None


def _step_positions(db, plan, spec, step):
    if step.condition.capture:
        return {_bound_position(db, plan, spec, step.id)} - {None}
    if step.module == "add":
        return set()
    if step.targets:
        ids = {_bound_position(db, plan, spec, alias) for alias in step.targets}
    else:
        ids = {_bound_position(db, plan, spec, step.intent.position_step)}
    return {pid for pid in ids if pid}


def tick(db, acct):
    from .bridge import expire_commands
    from .capture_management import inherited_stop, observe_prepared
    from .commands import blocking
    from .entry_preparation import WAITABLE, expire_unsent, prepared
    from .group_exit import awaiting_tp_clearance, interrupt_touch_exit
    from .group_exit import consume as consume_group
    from .group_exit import process as process_group
    from .managed_exit import evaluate, submit_trail, trail_candidate
    from .service import submit_command

    expire_commands(db, acct)
    at = now_ms()
    execution_blocked = bool(blockers(acct, at))
    inflight_id = blocking(db, acct.id, include_waiting_entries=False)
    unknown = bool(inflight_id and db.get(m.Command, inflight_id).state == "unknown")
    blocked = execution_blocked or inflight_id is not None
    plans = list(db.scalars(select(m.Plan).where(m.Plan.account_id == acct.id,
        m.Plan.state.in_({"approved", "active", "paused_entries", "expiring", "expired"})).order_by(m.Plan.id)))
    if not execution_blocked:
        from .manual import settle_closes
        settle_closes(db, acct, plans)
        plans = [p for p in plans if p.state != "completed"]
    preparations = {}
    closed_entries = set()
    for plan in plans:
        if plan.state == "expired" or not (preparation := prepared(db, plan)):
            continue
        spec = PlanSpec.model_validate(db.get(m.Revision, (plan.id, plan.approved_version)).spec)
        preparations[plan.id] = preparation
        if expire_unsent(db, acct, plan, spec, at) or plan.state == "approved":
            continue
        first = spec.steps[0]
        if first.condition.signal and first.condition.signal.trend_pending_v1:
            from .trend_pending import watch_invalidation
            watch_invalidation(db, preparation, first, at)
        if plan.state == "active" and spec.opening_policy:
            from .opening_execution import finish, update
            opening_cmd = entry_command(db,plan.id,plan.approved_version,first.id)
            if opening_cmd and opening_cmd.generation is not None:
                from .opening_execution import monitor_retest
                monitor_retest(db, acct, plan, spec, preparation, opening_cmd, at)
            if not opening_cmd or (opening_cmd.state == "accepted" and opening_cmd.generation is None):
                if not spec.opening_policy_v3 and at < spec.opening_policy["start"]:
                    from .opening_execution import preflight
                    preflight(db,acct,plan,spec,preparation,at,inflight_id)
                    closed_entries.add(plan.id)
                    record(db, plan, reason="MARKET_CLOSED")
                    continue
                observation = update(db, acct, plan, spec, preparation, at)
                if spec.opening_policy_v3 and not observation.get("start") and not observation.get("terminal"):
                    from .opening_execution import preflight
                    preflight(db,acct,plan,spec,preparation,at,inflight_id)
                    closed_entries.add(plan.id)
                    record(db,plan,reason="OPENING_WAIT" if observation.get("candidate") else "MARKET_CLOSED")
                    continue
                if observation.get("terminal"):
                    if opening_cmd:
                        opening_cmd.state = "expired"
                        opening_cmd.updated_at = at
                    finish(db, plan, acct, spec, observation)
                    closed_entries.add(plan.id)
                    continue
        if spec.touch:
            if execution_blocked or unknown:
                record(db, plan, reason="EXECUTION_NOT_READY")
            continue
        if (plan.state == "active" and not spec.split_entry and not first.condition.capture
                and first.intent.order_type in {"buy_stop","buy_limit","sell_stop","sell_limit"}
                and not db.scalar(select(m.Command.id).where(m.Command.plan_id == plan.id,
                    m.Command.version == plan.approved_version).limit(1))):
            from .entry_session import closed
            if closed(db, acct, first, at):
                closed_entries.add(plan.id)
                record(db, plan, reason="MARKET_CLOSED")
                continue
        baseline = preparation.value.get("resumed_at") or preparation.value["started_at"]
        if (first.condition.signal and not first.condition.signal.trend_pending_v1
                and baseline is not None and plan.state == "active"):
            from .entry_signal import observe
            observe(db, acct, plan, spec, first, baseline, at)
        if first.condition.capture and baseline is not None:
            observe_prepared(db, acct, plan, spec, first, baseline, at)
        if not (execution_blocked or unknown):
            continue
        state = db.get(m.ConditionState, (plan.id, plan.approved_version, first.id))
        evidence = state.evidence if state else {}
        reason = evidence.get("input_waiting") or "EXECUTION_NOT_READY"
        record(db, plan, reason=reason)
    from .portions import collect, next_reserved, suspend
    from .scale_engine import expand
    quotes = {}
    for plan in plans:
        if plan.state not in {"active", "paused_entries"}:
            continue
        revision = db.get(m.Revision, (plan.id, plan.approved_version))
        if not revision or not any(s.get("portions") or s.get("exit_window_seconds") for s in revision.spec["steps"]):
            continue
        try:
            spec = PlanSpec.model_validate(revision.spec)
            if not spec.management_due(at):
                collect(db, acct, plan, expand(db,acct,plan,spec), at, quotes)
        except CapabilityError as error:
            shared = next((s for s in spec.steps if s.portions), None)
            if shared:
                suspend(db, acct, plan, shared, error.code)
            else:
                record(db, plan, reason=error.code)
        except ValidationError:
            plan.state = "stopped"
            event(db, acct, "management_blocked", {"reason":"invalid_approved_version"},
                  plan_id=plan.id)
    from . import scale_engine
    additions=scale_engine.collect(db,acct,plans,at)
    if blocked:
        if inflight_id and not execution_blocked and not unknown:
            from .protection import observe_inflight
            observe_inflight(db, acct, plans, at)
        if execution_blocked or unknown:
            for plan in plans:
                if plan.state in {"active", "paused_entries", "expiring"}:
                    note_blocked_exposure(db, acct, plan, at,
                                          reason="RESULT_UNKNOWN" if unknown else "EXECUTION_NOT_READY")
        return
    # Evaluate all plans before choosing an eligible order. A frozen target still
    # needs reconciliation even when a higher priority rule wins this cycle.
    cancellations=[job for job in additions if job[-1].get("cancel")]
    if cancellations and scale_engine.send(db,acct,cancellations):
        return
    additions=[job for job in additions if not job[-1].get("cancel")]
    candidates = []
    new_captures = []
    touch_entries = []
    waiting_entry = blocking(db, acct.id)
    for plan in plans:
        if plan.id in closed_entries or plan.state in {"approved","stopped"}:
            continue
        preparation = preparations.get(plan.id)
        if plan.state == "expired" and preparation and not db.scalar(select(m.Command.id).where(
                m.Command.plan_id == plan.id, m.Command.generation.is_not(None)).limit(1)):
            continue
        try:
            spec = PlanSpec.model_validate(db.get(m.Revision, (plan.id, plan.approved_version)).spec)
        except ValidationError:
            plan.state = "stopped"
            event(db, acct, "management_blocked", {"reason": "invalid_approved_version"}, plan_id=plan.id)
            continue
        if spec.schema_version == 2:
            spec=expand(db,acct,plan,spec)
            from .pending_entry import manage as manage_pending_entry
            from .pending_entry import manage_split, unresolved_split
            from .positions import finish_flat

            has_frozen_exit = any(
                step.targets and (state := db.get(
                    m.ConditionState, (plan.id, plan.approved_version, step.id)))
                and state.evidence.get("exit_triggered") and not state.evidence.get("portion_blocked") and not state.evidence.get("consumed")
                for step in spec.steps)
            if has_frozen_exit and plan.state in {"active", "paused_entries", "expiring"}:
                if acct.snapshot.get("reconcile_next_snapshot"):
                    continue
                if process_group(db, acct, plan, spec, reconcile_only=True):
                    if plan.state == "stopped":
                        continue
                    return
            try:
                if spec.touch:
                    from .touch import state as touch_state
                    from .touch_execution import manage as manage_touch
                    data = touch_state(db,plan,spec.steps[0].id)
                    original = db.get(m.ConditionState,(plan.id,plan.approved_version,spec.steps[0].id))
                    inherited = not data and original and original.evidence.get("position_id")
                    if not inherited and (not data or not data.get("triggered")):
                        if data and data.get("parts"):
                            if manage_touch(db,acct,plan,spec,at,safety_only=True)=="sent":
                                return
                            if plan.state=="expired":
                                continue
                        touch_entries.append((plan,spec))
                        continue
                    status=None if inherited else manage_touch(db,acct,plan,spec,at)
                    if status=="sent":
                        return
                    if plan.state=="completed" or finish_flat(db,acct,plan):
                        continue
                elif spec.split_entry:
                    if not preparation:
                        plan.state = "stopped"
                        continue
                    if manage_split(db, acct, plan, spec, now_ms(), preparation):
                        if plan.state in {"stopped", "expired"}:
                            continue
                        return
                    if not unresolved_split(db, plan, spec) and finish_flat(db, acct, plan):
                        continue
                elif (finish_flat(db, acct, plan) or
                        manage_pending_entry(db, acct, plan, spec, now_ms(), preparation=preparation) in {"wait", "stop"}):
                    continue
            except CapabilityError as error:
                if error.code not in WAITABLE and error.code not in {"TICKET_CONFLICT", "INSTRUMENT_CHANGED"}:
                    raise
                record(db, plan, reason="BROKER_ACTION_BLOCKED")
                note_blocked_exposure(db, acct, plan, now_ms(), reason=error.code)
                continue
        entry_closed = not spec.entry_deadline and not spec.expires_at or now_ms() >= (spec.entry_deadline or spec.expires_at)
        ended = spec.management_due(now_ms())
        if spec.attached and not ended:
            from .position_watch import reconcile_holding

            if not reconcile_holding(db, acct, plan):
                continue
        capture = None if spec.touch else next((s for s in spec.steps if s.condition.capture), None)
        if capture and any(s.condition.scale for s in spec.steps):
            anchor = db.get(m.ConditionState,(plan.id,plan.approved_version,capture.id))
            if anchor and (pid:=anchor.evidence.get("position_id")) and db.get(m.Position,pid).status=="closed":
                # An independently managed scale-in can outlive its opening reference.
                capture=None
        if capture:
            if preparation and not db.scalar(select(m.Command.id).where(m.Command.plan_id == plan.id,
                    m.Command.generation.is_not(None)).limit(1)):
                new_captures.append((plan, spec, capture))
                continue
            coordinated = spec.schema_version == 2
            sent, state = check_capture(db, acct, plan, spec, capture, defer_stop=coordinated)
            if sent:
                return
            if ended or not state.get("filled") or state["status"] in {"needs_review", "completed"}:
                continue
        elif plan.state == "expired":
            continue
        pending_expiry = expiry_actions(db, acct, plan, spec, entry_closed=entry_closed, ended=ended, capture=capture)
        if pending_expiry is None:
            continue
        ready = []
        if spec.schema_version==2 and has_frozen_exit and not ended:
            for frozen_step in spec.steps:
                if not frozen_step.targets or frozen_step.portions:
                    continue
                frozen=db.get(m.ConditionState,(plan.id,plan.approved_version,frozen_step.id))
                if frozen and frozen.evidence.get("exit_triggered") and not frozen.evidence.get("consumed"):
                    ready.append((frozen_step,frozen.evidence.get("trigger")))
        if not ended and plan.state in {"active","paused_entries"} and (queued := next_reserved(db, plan, spec)):
            ready.append(queued)
        if not ended and plan.state in {"active", "paused_entries"}:
            if spec.touch:
                from .touch_guard import candidates as touch_guards
                ready.extend(touch_guards(db,acct,plan,spec,at))
            for alias in spec.positions:
                guard = inherited_stop(db, acct, plan, spec, alias, at)
                if guard:
                    ready.append(guard)
        if capture and coordinated and state.get("protection_status") == "candidate" and not state.get("waiting_for"):
            ready.append((capture, {"stop": state["protection_sl"]}))
        waiting, observed = None, None
        from .watch_policy import is_protection_version
        watch_protection = bool((spec.positions or spec.touch) and is_protection_version(db, plan))
        rule_checks = {}
        for step in spec.steps:
            if any(chosen.id==step.id for chosen,_ in ready):
                continue
            if step.condition.scale or step.portions or step.condition.capture or (step.targets and (ended or plan.state not in {"active","paused_entries"})):
                continue
            key = (plan.id, plan.approved_version, step.id)
            row = db.get(m.ConditionState, key)
            if row and row.evidence.get("exit_interrupted"):
                continue
            alias = step.trigger if step.module == "add" else step.intent.position_step
            if spec.schema_version == 2 and alias:
                binding = db.get(m.ConditionState, (plan.id, plan.approved_version, alias))
                if binding and binding.evidence.get("transferred_to"):
                    continue
                if binding and binding.evidence.get("position_id"):
                    pos = db.get(m.Position, binding.evidence["position_id"])
                    if pos.status == "closed" and not (spec.touch and step.targets and step.trigger==spec.steps[0].id) and (
                            not step.exit_scope or step.condition.source == "mt4_r_v1"):
                        continue
            if step.condition.kind in {"protection_v1","boundary_v1"} and alias and (
                    not binding or not binding.evidence.get("position_id")):
                continue
            if step.condition.kind == "expiry" and step not in pending_expiry:
                continue
            if ended and step.condition.kind != "expiry":
                continue
            if ((entry_closed and step.module != "add") or waiting_entry or acct.snapshot.get("protection_conflicts")) and step.intent.action == "open":
                continue
            if plan.state == "paused_entries" and step.intent.action == "open":
                continue
            if spec.split_entry and step.id == spec.steps[1].id:
                first = db.scalar(select(m.Command).where(m.Command.plan_id == plan.id,
                    m.Command.version == plan.approved_version, m.Command.step_id == spec.steps[0].id))
                if not first or first.state != "succeeded":
                    continue
            dependency = None
            if step.after:
                prerequisite = entry_command(db, plan.id, plan.approved_version, step.after)
                dependency = prerequisite if prerequisite and prerequisite.state == "succeeded" else None
                inherited = db.get(m.ConditionState, (plan.id, plan.approved_version, step.after))
                if not dependency and not (inherited and inherited.evidence.get("confirmed")):
                    if (prerequisite and prerequisite.state in {"rejected", "expired"} and
                            prerequisite.payload["action"] == "modify" and prerequisite.payload.get("tp") == "0"):
                        if (spec.touch and step.module == "exit") or watch_protection:
                            interrupt_touch_exit(db, acct, plan, step, "BROKER_TP_CLEAR_FAILED")
                            continue
                        plan.state = "stopped"
                        event(db, acct, "management_blocked", {"step_id": step.id, "reason": "BROKER_TP_CLEAR_FAILED"},
                              plan_id=plan.id)
                        break
                    continue
            if step.exit_scope:
                try:
                    if awaiting_tp_clearance(db, acct, plan, spec, step):
                        waiting = "RECONCILIATION_REQUIRED"
                        continue
                except CapabilityError as error:
                    if (spec.touch and step.module == "exit") or watch_protection:
                        interrupt_touch_exit(db, acct, plan, step, error.code)
                        continue
                    plan.state = "stopped"
                    event(db, acct, "management_blocked", {"step_id": step.id, **error.result()}, plan_id=plan.id)
                    break
            if db.scalar(select(m.Command.id).where(m.Command.plan_id == plan.id,
                                 m.Command.version == plan.approved_version, m.Command.step_id == step.id)):
                continue
            current = None
            if row and (row.evidence.get("consumed") or row.evidence.get("entry_skipped")):
                continue
            if step.exit_window_seconds:
                signal = row.evidence.get("exit_signal") if row else None
                if signal and not row.evidence.get("exit_triggered"):
                    if at >= signal["execution_deadline"]:
                        consume_group(db, acct, plan, step, "EXIT_WINDOW_MISSED")
                        row.evidence = {**row.evidence, "window_missed": True}
                    else:
                        ready.append((step, signal))
                continue
            if step.targets and step.intent.close_remaining and row and row.evidence.get("flat_signal"):
                signal = row.evidence["flat_signal"]
                if at >= signal["execution_deadline"]:
                    suspend(db, acct, plan, next(s for s in spec.steps if s.portions), "EXIT_WINDOW_MISSED")
                    row.evidence = {**row.evidence, "consumed":True, "reason":"EXIT_WINDOW_MISSED"}
                else:
                    ready.append((step, signal))
                continue
            if (step.targets and step.intent.close_remaining and not step.after
                    and (step.condition.market or step.condition.managed_exit)
                    and any(s.portions for s in spec.steps)):
                # collect already evaluated this scope against all members' fill times.
                continue
            if step.condition.signal:
                if not preparation:
                    continue
                if step.condition.signal.trend_pending_v1:
                    ready.append((step, {"observed_at": at}))
                    continue
                if step.intent.order_type in {"buy", "sell"}:
                    current = row.evidence.get("frozen_trigger") if row else None
                    if not current or at >= current["execution_deadline"]:
                        continue
            trigger = step.condition.managed_exit
            if trigger and trigger.candle and not trigger.boundary and not (row and row.evidence.get("exit_triggered")):
                prior = row.evidence if row else {}
                if 0 <= at - prior.get("checked_at", 0) < 5_000:
                    waiting = prior.get("waiting_reason") or waiting
                    continue
                rule_checks[step.id] = {"checked_at": at, "waiting_reason": None}
            if step.intent.sl_policy == "confirmed_trail_v1":
                try:
                    current = trail_candidate(db, acct, plan, step, at)
                except CapabilityError as error:
                    waiting = error.code
                    rule_checks.setdefault(step.id, {"checked_at": at})["waiting_reason"] = waiting
                    if error.code in {"EXIT_WINDOW_MISSED","POSITION_CHANGED", "MANUAL_POSITION_CONFLICT",
                                      "MANAGEMENT_CONFLICT", "SOURCE_BINDING_CHANGED", "STOP_REQUIRED"}:
                        plan.state = "stopped"
                        event(db, acct, "management_blocked", {"step_id": step.id, **error.result()}, plan_id=plan.id)
                        break
                    continue
                if not current:
                    continue
                ready.append((step, current))
                continue
            if step.condition.kind == "immediate" and step.intent.position_step and step.intent.tp is not None:
                quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
                if not quote or not 0 <= now_ms() - quote["observed_at"] <= 15_000:
                    waiting = "QUOTE_STALE"
                    continue
                # The approval already authorizes setting TP. Recheck the broker
                # facts and use the current quote during command registration.
                current = {"observed_at": quote["observed_at"], "source": "broker_protection"}
            elif step.condition.managed_exit and not (row and row.evidence.get("exit_triggered")):
                try:
                    original = position_origin(db, acct, plan.id, plan.approved_version, step.trigger or step.intent.position_step)
                    orders = []
                    if step.condition.kind == "net_profit":
                        from .handoff import verified_order

                        for target in step.targets:
                            pid = _bound_position(db, plan, spec, target)
                            if not pid and target in (spec.positions.keys() | spec.external.keys()):
                                fail("MANAGEMENT_CONFLICT", "组内缺少已批准的持仓")
                            if pid and (pos := db.get(m.Position, pid)).status != "closed":
                                from .revisions import owner

                                grant = owner(db, acct, pid)
                                if not grant or grant.plan_id != plan.id or grant.version != plan.approved_version:
                                    fail("MANAGEMENT_CONFLICT", "持仓管理权已变化")
                                orders.append(verified_order(db, acct, pos))
                    revision = db.get(m.Revision, (plan.id, plan.approved_version))
                    if step.condition.kind == "boundary_v1":
                        from .boundaries import observe
                        current = observe(db, acct, plan, step, original, at)
                        row = db.get(m.ConditionState, key)
                    else:
                        current = evaluate(db, acct, step, original, at, orders=orders, since=revision.approved_at)
                except CapabilityError as error:
                    waiting = error.code
                    if step.id in rule_checks:
                        rule_checks[step.id]["waiting_reason"] = waiting
                    if waiting in {"EXIT_WINDOW_MISSED", "SOURCE_BINDING_CHANGED", "DRAWING_BINDING_CHANGED", "MANAGEMENT_CONFLICT"}:
                        if (spec.touch and step.module == "exit") or watch_protection:
                            interrupt_touch_exit(db, acct, plan, step, error.code)
                            continue
                        plan.state = "stopped"
                        event(db, acct, "management_blocked", {"step_id": step.id, **error.result()}, plan_id=plan.id)
                        break
                    continue
                if not current:
                    continue
                if current.get("consume"):
                    consume_group(db, acct, plan, step, current["consume"])
                    continue
            elif step.condition.kind in {"at_or_above", "at_or_below"}:
                from .position_watch import level_observation
                from .entry_session import management_wait

                quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
                if not quote or not 0 <= now_ms() - quote["observed_at"] <= 15000:
                    waiting = "QUOTE_STALE"
                    continue
                try:
                    if management_wait(acct, step, at):
                        waiting = "MARKET_CLOSED"
                        continue
                    if step.module == "add" and now_ms() >= spec.add_deadline:
                        continue
                    original = position_origin(db, acct, plan.id, plan.approved_version,
                        step.trigger if step.module == "add" else step.intent.position_step)
                    current = level_observation(original, level_quote(db, acct, step, quote, at), step.condition)
                    if current and step.condition.market and current["observed_at"] < (original.get("filled_at_utc") or original.get("observation_floor") or 0):
                        continue
                except CapabilityError as error:
                    if error.code == "QUOTE_STALE":
                        waiting = error.code
                        continue
                    if error.code != "DEPENDENCY_PENDING":
                        if (spec.touch and step.module == "exit") or watch_protection:
                            interrupt_touch_exit(db, acct, plan, step, error.code)
                            continue
                        plan.state = "stopped"
                        event(db, acct, "management_blocked", error.result(), plan_id=plan.id)
                        break
                    continue
                if not current:
                    continue
            elif row and row.evidence.get("exit_triggered"):
                try:
                    resolve_position(db, acct, plan.id, plan.approved_version, step.intent)
                except CapabilityError as error:
                    if error.code == "POSITION_CLOSED":
                        row.evidence = {**row.evidence, "exit_triggered": False, "consumed": True}
                        continue
                    if error.code == "DEPENDENCY_PENDING":
                        continue
                    if (spec.touch and step.module == "exit") or watch_protection:
                        interrupt_touch_exit(db, acct, plan, step, error.code)
                        continue
                    plan.state = "stopped"
                    event(db, acct, "management_blocked", error.result(), plan_id=plan.id)
                    break
                current = row.evidence
                stale = (now_ms() >= current["execution_deadline"] if "execution_deadline" in current
                         else not 0 <= now_ms() - current["observed_at"] <= 15_000)
                if stale:
                    if (spec.touch and step.module == "exit") or watch_protection:
                        interrupt_touch_exit(db, acct, plan, step, "exit_signal_stale")
                        continue
                    plan.state = "stopped"
                    event(db, acct, "management_blocked", {"reason": "exit_signal_stale", "step_id": step.id},
                          plan_id=plan.id)
                    break
            elif step.condition.drawing:
                from .drawing_exit import observed_cross

                entry = entry_command(db, plan.id, plan.approved_version, step.intent.position_step)
                if not entry:
                    continue
                order = (entry.result or {}).get("order", {})
                since = max(entry.updated_at, dependency.updated_at if dependency else 0)
                if order.get("status") == "pending":
                    fill = db.scalar(select(m.Event).where(m.Event.account_id == acct.id,
                        m.Event.source_key == "fill:" + entry.id))
                    if not fill:
                        continue
                    since = max(since, fill.observed_at)
                resumed = db.scalar(select(func.max(m.Event.observed_at)).where(
                    m.Event.plan_id == plan.id, m.Event.kind == "plan_reactivated"))
                current = observed_cross(db, step.condition.drawing, max(since, resumed or 0), now_ms())
                if not current:
                    continue
            elif step.condition.kind in {"cross_above", "cross_below"}:
                try:
                    if step.condition.dynamic:
                        from .inputs import composite_sample
                        current = composite_sample(db, step.condition.dynamic, row.evidence if row else None, at=now_ms())
                    else:
                        quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
                        if not quote or not 0 <= now_ms() - quote["observed_at"] <= 15_000:
                            waiting = "QUOTE_STALE"
                            continue
                        price = quote["bid"]
                        if step.condition.source == "mt4_r_v1":
                            entry = entry_command(db, plan.id, plan.approved_version, step.intent.position_step)
                            if not entry or not (entry.result or {}).get("order"):
                                continue
                            original = filled_order(db, acct, entry)
                            risk = abs(Decimal(original["open_price"]) - Decimal(original["sl"]))
                            if risk <= 0:
                                fail("ORIGINAL_R_UNKNOWN", "Original protected risk is not positive")
                            sign = 1 if original["order_type"].startswith("buy") else -1
                            exit_price = quote["bid"] if sign == 1 else quote["ask"]
                            price = str(sign * (Decimal(exit_price) - Decimal(original["open_price"])) / risk)
                        current = {"price": price, "threshold": step.condition.threshold,
                                   "threshold_version": f"{plan.approved_version}:{step.condition.threshold}",
                                   "observed_at": quote["observed_at"], "source": step.condition.source}
                except (CapabilityError, ValueError) as error:
                    waiting = getattr(error, "code", "ANALYSIS_INPUT_PENDING")
                    # Discard crossing baseline across unavailable or unknown sessions.
                    unavailable = {"unavailable_at": now_ms(), "reason": str(error)}
                    if row and row.evidence.get("frozen_atr"):
                        unavailable["frozen_atr"] = row.evidence["frozen_atr"]
                    if row:
                        row.evidence = unavailable
                    else:
                        db.add(m.ConditionState(plan_id=plan.id, version=plan.approved_version,
                                                step_id=step.id, evidence=unavailable))
                    continue
                observed = current.get("observed_at")
                previous = row.evidence if row and "price" in row.evidence else None
                fired = crossing(previous, current, step.condition.kind)
                if row:
                    row.evidence = current
                else:
                    row = m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id, evidence=current)
                    db.add(row)
                if not fired:
                    continue
            if current and step.intent.position_step and not step.targets and not current.get("exit_triggered"):
                # Latch only an eligible position's exit. Persist simultaneous triggers
                # before dispatching the first step in approved list order.
                try:
                    resolve_position(db, acct, plan.id, plan.approved_version, step.intent)
                except CapabilityError as error:
                    if error.code == "ALREADY_PROTECTED":
                        if not row:
                            row = m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id)
                            db.add(row)
                        row.evidence = {"consumed": True, "confirmed": True, "reason": error.code, "observed_at": now_ms()}
                        event(db, acct, "protection_preserved", {"step_id": step.id}, plan_id=plan.id)
                        continue
                    if error.code in {"DEPENDENCY_PENDING", "POSITION_CLOSED"}:
                        continue
                    if (spec.touch and step.module == "exit") or watch_protection:
                        interrupt_touch_exit(db, acct, plan, step, error.code)
                        continue
                    plan.state = "stopped"
                    event(db, acct, "management_blocked", error.result(), plan_id=plan.id)
                    break
                current = {**current, "exit_triggered": True}
                if row:
                    row.evidence = current
                else:
                    db.add(m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id, evidence=current))
            ready.append((step, current))
        for step_id, check in rule_checks.items():
            row = db.get(m.ConditionState, (plan.id, plan.approved_version, step_id))
            if row:
                row.evidence = {**row.evidence, **check}
            elif not any(step.id == step_id and step.targets for step, _ in ready):
                db.add(m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step_id, evidence=check))
        if plan.state == "stopped":
            continue
        if not capture:
            record(db, plan, reason=waiting, input_at=observed)
        for step, current in ready:
            candidates.append({"plan": plan, "spec": spec, "step": step, "current": current})
    for index, item in enumerate(candidates):
        item["index"] = index
    selected_reducing = set()
    legacy_reduction = False
    flat_positions = set()
    for item in candidates:
        if item["spec"].schema_version == 2 and item["step"].module == "exit":
            positions = _step_positions(db, item["plan"], item["spec"], item["step"])
            if item["step"].exit_scope:
                selected_reducing |= positions
            else:
                legacy_reduction = legacy_reduction or bool(positions)
            if item["step"].intent.close_remaining:
                flat_positions |= positions
    for item in candidates:
        if item["spec"].schema_version != 2:
            continue
        step = item["step"]
        if step.module == "add":
            # A reducing exit has account-wide priority in this round. An add
            # covered by it is permanently skipped rather than replayed later.
            target = _bound_position(db, item["plan"], item["spec"], step.trigger)
            if legacy_reduction or target in selected_reducing:
                consume_group(db, acct, item["plan"], step, "REDUCTION_PRIORITY")
                item["skip"] = True
        elif not step.intent.close_remaining:
            positions = _step_positions(db, item["plan"], item["spec"], step)
            if positions and positions <= flat_positions:
                if step.module != "protection":
                    consume_group(db, acct, item["plan"], step, "CLOSE_PRIORITY")
                item["skip"] = True
    effective = [item for item in candidates if not item.get("skip")
                 and item["plan"].state != "stopped"]

    def key(item):
        plan, spec, step = item["plan"], item["spec"], item["step"]
        if spec.schema_version != 2:
            # Legacy approvals explicitly ordered their steps.
            return (0, item["index"])
        if step.condition.capture:
            sign = -1 if step.intent.order_type.startswith("buy") else 1
            return (1, 2, sign * Decimal(item["current"]["stop"]), 0, step.priority, "", step.id, plan.id)
        from .coordination import candidate_tier
        tier = candidate_tier(step)
        if step.portions:
            queue = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
            if queue and queue.evidence.get("tightened_first"):
                tier = 1.5
        alias = step.trigger or step.intent.position_step
        binding = db.get(m.ConditionState, (plan.id, plan.approved_version, alias)) if alias else None
        position_id = (binding.evidence.get("position_id") if binding else None) or \
            spec.positions.get(alias) or (spec.positions.get(step.trigger) if step.trigger else None) or ""
        approval = db.get(m.Revision, (plan.id, plan.approved_version))
        approval_at = approval.approved_at or 0
        tightness = Decimal(0)
        if step.module == "protection" and binding:
            anchor = binding.evidence.get("anchor") or {}
            if anchor:
                tightness = Decimal((item["current"] or {}).get("stop") or step.intent.sl or anchor.get("open_price", "0")) * (
                    -1 if anchor.get("order_type") == "buy" else 1)
        if spec.opening_policy and step.module == "entry" and plan.id in preparations:
            return (1, tier, tightness, preparations[plan.id].value.get("opening",{}).get("window") or spec.opening_policy.get("window") or spec.opening_policy["deadline"],
                    preparations[plan.id].value.get("started_at") or approval_at, plan.id, step.id, plan.id)
        return (1, tier, tightness, approval_at, step.priority, position_id, step.id, plan.id)

    for item in sorted(effective, key=key):
        if (item["step"].intent.action=="open" and not item["step"].condition.capture and item["step"].module!="add"
                and additions and not blocking(db,acct.id)):
            if scale_engine.send(db,acct,additions):
                return
            additions=[]
        plan, spec, step, current = item["plan"], item["spec"], item["step"], item["current"]
        if plan.state == "stopped":
            continue
        if step.condition.capture:
            if current.get("touch_guard"):
                from .touch_guard import submit as submit_touch_guard
                if submit_touch_guard(db,acct,plan,spec,step.id,at):
                    return
                continue
            if current.get("inherited"):
                if inherited_stop(db, acct, plan, spec, step.id, at, defer=False):
                    return
                continue
            sent, _ = check_capture(db, acct, plan, spec, step)
            if sent:
                return
            continue
        if step.targets:
            if process_group(db, acct, plan, spec, selected=step, observation=current):
                return
            continue
        try:
            if step.intent.sl_policy == "confirmed_trail_v1":
                if submit_trail(db, acct, plan, spec, step, current, now_ms()):
                    if queued := next_reserved(db, plan, spec):
                        queue = db.get(m.ConditionState,(plan.id, plan.approved_version, queued[0].id))
                        queue.evidence = {**queue.evidence, "tightened_first": True}
                    return
                continue
            command = submit_command(db, acct, SubmitCommand(account_id=acct.id, plan_id=plan.id,
                version=plan.approved_version, step_id=step.id,
                idempotency_key=f"auto:{plan.id}:{plan.approved_version}:{step.id}"), triggered=True, trigger_evidence=current)
            if step.exit_window_seconds:
                row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
                row.evidence = {**row.evidence, "command_id":command["id"], "consumed":True}
            event(db, acct, "management_triggered", {"step_id": step.id}, plan_id=plan.id, command_id=command["id"])
            return
        except CapabilityError as error:
            if error.code == "TREND_COVERAGE_UNKNOWN" and plan.id in preparations:
                record(db, plan, reason=error.code)
                continue
            if error.code in {"TREND_INVALIDATED", "TREND_MISSED", "TREND_WINDOW_SHORT"}:
                from .trend_pending import consume
                consume(db, acct, plan, step, error.code)
                continue
            if (plan.id in preparations and (step.id == spec.steps[0].id or spec.split_entry and step.module == "entry") and
                    (error.code in WAITABLE | {"PROTECTION_DISTANCE", "ANALYSIS_INPUT_PENDING", "SOURCE_NOT_READY"}
                    or (step.condition.signal and step.condition.signal.trend_pending_v1
                        and error.code in {"ENTRY_LEVEL_PASSED", "GROUP_RISK_LIMIT", "SHARE_UNEXECUTABLE", "LOT_STEP", "LOT_REMAINDER"})
                    or (step.initial_stop_v1 and error.code in {"GROUP_RISK_LIMIT","SHARE_UNEXECUTABLE","LOT_STEP","LOT_REMAINDER"}))):
                record(db, plan, reason=error.code)
                continue
            if spec.split_entry and step.id == spec.steps[1].id:
                from .pending_entry import skip_split_remainder

                skip_split_remainder(db, acct, plan, step, error.code)
                continue
            if (step.condition.managed_exit or step.condition.kind in {"at_or_above", "at_or_below"}
                    or (step.module == "protection" and is_protection_version(db, plan))) and error.code in {
                    "QUOTE_STALE", "SPREAD_LIMIT", "PROTECTION_DISTANCE", "ALREADY_PROTECTED"}:
                if error.code == "SPREAD_LIMIT":
                    row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
                    if row:
                        row.evidence = {**row.evidence, "last_rejection": error.result(),
                                        "last_rejected_at": now_ms()}
                continue
            if error.code == "SHARE_UNEXECUTABLE" and step.intent.action == "open":
                state = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
                evidence = {**(current or {}), "entry_skipped": True, "reason": error.code}
                if state:
                    state.evidence = evidence
                else:
                    db.add(m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id, evidence=evidence))
                event(db, acct, "entry_skipped", {"step_id": step.id, "reason": error.code}, plan_id=plan.id)
                continue
            if step.module == "add" and error.code in {"CONDITION_REQUIRED","ADD_LIMIT","GROUP_RISK_LIMIT",
                    "MARGIN_LIMIT","RISK_LIMIT","ADD_EXPIRED","ACCOUNT_RISK_LIMIT","FX_QUOTE_STALE"}:
                record(db,plan,reason=error.code)
                continue
            if error.code in {"NOT_READY", "DEPENDENCY_PENDING", "ENTRIES_PAUSED", "POSITION_CLOSED", "EQUITY_PAUSED",
                               "EQUITY_LIMIT", "EQUITY_BASIS_PENDING", "ACCOUNT_RISK_UNKNOWN"}:
                continue
            if ((spec.touch and step.module == "exit" and step.intent.action == "close")
                    or (step.module == "protection" and is_protection_version(db, plan))):
                interrupt_touch_exit(db, acct, plan, step, error.code)
                continue
            if step.exit_window_seconds and step.intent.action == "close":
                consume_group(db, acct, plan, step, error.code)
                if plan.state == "active":
                    plan.state = "paused_entries"
                event(db, acct, "management_blocked", {"step_id":step.id, **error.result()}, plan_id=plan.id)
                continue
            if error.code == "OPENING_ENDED" and plan.id in preparations:
                from .opening_execution import finish
                finish(db, plan, acct, spec, preparations[plan.id].value["opening"])
                continue
            if error.code == "ENTRY_LEVEL_PASSED":
                from .pending_entry import _state
                _state(db, plan, step, {"status": "needs_review", "reason": error.code})
            if (step.condition.signal and step.intent.action == "open"
                    and error.code in {"SOURCE_BINDING_CHANGED", "DRAWING_BINDING_CHANGED"}):
                from .pending_entry import _state
                _state(db, plan, step, dict(status="needs_review", reason=error.code,
                                            input_reason=error.message, input_waiting=error.code))
                plan.state = "paused_entries"
            else:
                plan.state = "stopped"
            event(db, acct, "management_blocked", error.result(), plan_id=plan.id)
            continue

    if blocking(db, acct.id):
        return
    if scale_engine.send(db, acct, additions):
        return
    for plan, spec in touch_entries:
        if manage_touch(db,acct,plan,spec,now_ms())=="sent":
            return
    for plan, spec, capture in new_captures:
        sent, _ = check_capture(db, acct, plan, spec, capture)
        if sent:
            return


def check_capture(db, acct, plan, spec, capture, *, defer_stop=False):
    from .capture_management import process

    sent = process(db, acct, plan, spec, capture, defer_stop=defer_stop)
    state = db.get(m.ConditionState, (plan.id, plan.approved_version, capture.id)).evidence
    if not sent and state.get("waiting_for") and (state.get("filled") or state.get("ticket")):
        if note_blocked_exposure(db, acct, plan, now_ms(), reason=state["waiting_for"]):
            return sent, state
    record(db, plan, reason=state.get("waiting_for") or state.get("reason"),
           input_at=(state.get("observed_source") or state.get("source") or {}).get("reference_end"))
    return sent, state


def note_blocked_exposure(db, acct, plan, at, *, reason="EXECUTION_NOT_READY"):
    """Warn only when broker exposure has a protection or cancellation due."""
    from .candle_capture import capture_period

    revision = db.get(m.Revision, (plan.id, plan.approved_version))
    if not revision:
        return False
    spec = PlanSpec.model_validate(revision.spec)
    cutoff = spec.entry_deadline or spec.expires_at
    action = None
    for step in spec.steps:
        row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
        state = row.evidence if row else {}
        if step.condition.capture:
            binding = step.condition.capture
            start = state.get("trigger_bar_start")
            if (state.get("filled") and start is not None and state.get("status") != "completed"
                    and (spec.schema_version == 1 or binding.protect_fill)
                    and state.get("protection_status") not in {"done", "no_improvement", "disabled"}
                    and capture_period(at, binding.timeframe, binding.calendar)[0] > start):
                action = "protect"
            elif state.get("ticket") and not state.get("filled") and (
                    (cutoff is not None and at >= cutoff) or plan.state == "paused_entries" or state.get("frozen_trigger")):
                action = "cancel"
        if not action and state.get("exit_triggered") and not state.get("consumed"):
            if (step.intent.action == "modify" and not step.targets
                    and step.intent.sl_policy == "entry_break_even_v1"):
                edits = db.scalars(select(m.Command).where(
                    m.Command.account_id == acct.id, m.Command.plan_id == plan.id,
                    m.Command.version == plan.approved_version, m.Command.step_id == step.id,
                )).all()
                if len(edits) == 1 and verified_stop(edits[0]):
                    continue
            action = "protect" if step.intent.action == "modify" else "close"
        if action:
            break
    if not action and cutoff is not None and at >= cutoff:
        for command in db.scalars(select(m.Command).where(m.Command.plan_id == plan.id,
                m.Command.version == plan.approved_version, m.Command.state == "succeeded")):
            order = (command.result or {}).get("order") or {}
            if command.payload["action"] == "open" and order.get("status") == "pending" and any(
                    live["ticket"] == order["ticket"] and live["status"] == "pending"
                    for live in acct.snapshot.get("orders", [])):
                action = "cancel"
                break
    if not action:
        return False
    record(db, plan, reason="BROKER_ACTION_BLOCKED")
    event(db, acct, "broker_action_blocked", {"reason": reason, "action": action}, plan_id=plan.id,
          key=f"blocked-broker-action:{plan.id}:{plan.approved_version}:{action}")
    return True
