"""Account-locked supervisor for repeated, explicitly authorized scale-in opportunities."""

from copy import deepcopy
from decimal import Decimal as D

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from . import scale_parts
from . import scale_signals as sig
from .candle_capture import capture_period
from .domain import ACTIVE, FRESH_MS, digest, fail, order_hash
from .entry_session import check_pending_window as check_pending_window
from .group_risk import exposure
from .handoff import verified_order
from .inputs import candle_capture_bar
from .market_basis import level_quote
from .money import usd_tick_value
from .order_target import contract
from .revisions import owner
from .scale_calendar import periods
from .scale_math import allocation, boundary, fmt
from .scale_review import parts, progress, source

WAIT = {
    "TOUCH_UNAVAILABLE",
    "ORDER_CAPACITY",
    "MANAGEMENT_CAPACITY",
    "QUOTE_STALE",
    "DEPENDENCY_PENDING",
    "ANALYSIS_INPUT_PENDING",
    "SOURCE_NOT_READY",
    "NOT_READY",
    "SPREAD_LIMIT",
}
LIMITS = {
    "RISK_LIMIT",
    "ACCOUNT_RISK_LIMIT",
    "GROUP_RISK_LIMIT",
    "MARGIN_LIMIT",
    "SCALE_GAP",
    "SCALE_LIMIT",
    "EMPTY_BODY",
    "PENDING_DISTANCE",
    "PENDING_WINDOW_SHORT",
    "ENTRY_LEVEL_PASSED",
    "PROTECTION_DISTANCE",
    "ADD_LIMIT",
    "LOT_STEP",
}


def fact(db, plan, key):
    return db.get(m.ConditionState, (plan.id, plan.approved_version, key))


def store(db, acct, plan, step, state):
    from .events import event

    row = fact(db, plan, step.id)
    old = row.evidence if row else {}
    if old == state:
        return
    if not row:
        row = m.ConditionState(plan_id=plan.id, version=plan.approved_version, step_id=step.id)
        db.add(row)
    if state.get("batch"):
        state["reservation"] = scale_parts.reserve(state["batch"])
    elif partial := state.get("partial"):
        state["reservation"] = dict(lots=partial["remaining"], risk=partial["risk"], count=0)
    elif request := state.get("request"):
        state["reservation"] = dict(lots=request["lots"], risk=request.get("risk"), count=1)
    else:
        state.pop("reservation", None)
    row.evidence = state
    if any(
        old.get(k) != state.get(k)
        for k in ("status", "last_result", "stopped", "command", "reason")
    ):
        event(
            db,
            acct,
            "scale_updated",
            dict(
                step_id=step.id,
                status=state.get("status"),
                reason=state.get("reason") or (
                    (state.get("last_result") or {}).get("reason")
                    if old.get("last_result") != state.get("last_result") else None
                ),
                scale_order=state.get("last_fill") if old.get("last_fill") != state.get("last_fill")
                else state.get("pending"),
                scale_target=(state.get("last_result") or {}).get("target")
                if old.get("last_result") != state.get("last_result") else None,
                version=plan.approved_version,
                group_id=state.get("group"),
                used_lots=state.get("used_lots"),
            ),
            plan_id=plan.id,
        )
    db.flush()


def reference(db, acct, plan, step):
    ref = fact(db, plan, step.trigger)
    if not ref or not ref.evidence.get("position_id"):
        return None
    pos = db.get(m.Position, ref.evidence["position_id"])
    grant = owner(db, acct, pos.id) if pos else None
    if (
        not pos
        or pos.account_id != acct.id
        or not grant
        or grant.plan_id != plan.id
        or grant.version != plan.approved_version
    ):
        fail("MANAGEMENT_CONFLICT", "加仓参考仓已转交或平仓")
    if pos.status != "open":
        fail("POSITION_CLOSED", "参考仓已平仓")
    return pos


def market(db, acct, step, at):
    q = level_quote(db, acct, step, None, at)
    if not q or not 0 <= at - q["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE", "等待自建行情")
    return q


def bars(db, step, mode, timeframe, state, at, tick, cache):
    mode_state = state.setdefault(mode, {})
    if mode_state.get("frozen") or mode_state.get("next_check", 0) > at:
        return
    binding = source(step, timeframe)
    since = max(
        state["eligible"],
        state["since"],
        state.get("started" if mode == "once" else "repeat_from", 0),
    )
    cursor = mode_state.get("end", since)

    def read(left):
        key = (binding.composite_id, binding.revision_id, binding.history_version_id, binding.mapping_id, binding.calendar, timeframe, left)
        if key not in cache:
            cache[key] = candle_capture_bar(db, binding, left, at=at)
        return cache[key]

    for n, (left, end) in enumerate(periods(db, binding, cursor, at)):
        if n >= 64:
            fail("ANALYSIS_INPUT_PENDING", "正在按顺序补查已确认柱")
        if "close" not in mode_state:
            previous = prior(db, binding, left)
            prev = read(previous)["bar"]
            if not prev.get("complete") or not prev.get("source_confirmed") or prev.get("session_conflict"):
                fail("ANALYSIS_INPUT_PENDING", "等待完整前序柱")
            mode_state["close"] = str(prev["close"])
        sample = read(left)
        if sample["bar"]["end"] != end:
            fail("ANALYSIS_INPUT_PENDING", "确认柱时间不一致")
        sig.candle(state, step, mode, sample["bar"], sample["atr"], tick)
        if mode_state.get("frozen"):
            break
    mode_state["next_check"] = capture_period(at, timeframe, binding.calendar)[1]


def prior(db, binding, left):
    start = left - (60_000 if binding.timeframe == "M1" else 86400000)
    recent = list(periods(db, binding, start, left))
    if not recent:
        recent = list(periods(db, binding, left - 10 * 86400000, left))
    if not recent:
        fail("ANALYSIS_INPUT_PENDING", "等待上一交易柱")
    return recent[-1][0]


def crossed(step, mode, quote, price):
    d = sig.direction(step)
    value = quote.get("ask" if d == 1 else "bid")
    if not value:
        fail("ANALYSIS_INPUT_PENDING", "缺少同侧报价")
    sign = -d if mode == "limit" else d
    return sign * (D(value) - D(price)) >= 0


def observe(db, acct, plan, spec, step, state, at, cache):
    policy = step.condition.scale
    pos = reference(db, acct, plan, step)
    if not pos:
        state["status"] = "waiting_entry"
        return
    rule = contract(acct, step.intent)
    d = sig.direction(step)
    tick = D(rule["tick_size"])
    group = db.get(m.TradingGroup, pos.group_id)
    state.update(group=group.id, reference=pos.id)
    grant = owner(db, acct, pos.id)
    state.setdefault("since", grant.started_at)
    if at >= spec.add_deadline:
        sig.stop(state, "ADD_EXPIRED", at)
        return
    if state.get("stopped"):
        return
    if state.get("gap_since"):
        state.update(status="needs_review", reason="COVERAGE_UNKNOWN")
    stats = progress(db, acct, group, {**pos.anchor, "position_id": pos.id}, d)
    sizes = allocation(policy, rule, D(pos.anchor["lots"]), spec.max_adds, d, **stats)
    state.update(
        used_lots=fmt(stats["used"]),
        count=stats["count"],
        index=stats["index"],
        sizes=sizes,
        last=fmt(stats["last"]),
    )
    if stats["once_used"]:
        state["once_done"] = True
    if sizes["reachable"] == "0" or (
        not sizes["next_lots"] and (not policy.once or state.get("once_done"))
    ):
        sig.stop(state, "ADD_LIMIT", at)
        return
    quote = market(db, acct, step, at)
    if quote["observed_at"] < max(state["since"], state.get("observed", 0)):
        fail("QUOTE_STALE", "等待新报价")
    day, end = capture_period(at, "D1", step.condition.market.calendar)
    if state.get("pending") and state["request"]["deadline"] <= at:
        state["cancel"] = "EXPIRED"
        return
    if day != state.get("day"):
        state.update(day=day, day_end=end)
        state.pop("daily", None)
        state.pop("range", None)
    mark = sig.held_price(quote, d)
    if policy.stop_at and d * (mark - D(policy.stop_at)) >= 0:
        sig.stop(state, "STOP_PRICE", at)
        return
    previous = state.get("observed", state["since"])
    if quote["observed_at"] - previous > FRESH_MS and (
        policy.stop_at
        or state.get("once", {}).get("target")
        and policy.once.confirmation == "intrabar"
    ):
        state["gap_since"] = previous
        state["observed"] = quote["observed_at"]
        state["paused"] = True
        plan.state = "paused_entries"
        state["status"] = "needs_review"
        state["reason"] = "COVERAGE_UNKNOWN"
        if state.get("pending"):
            state["cancel"] = "COVERAGE_UNKNOWN"
        return
    if state.get("gap_since"):
        state["observed"] = quote["observed_at"]
        return
    if policy.daily and day >= state["since"]:
        side = quote.get("ask" if d == 1 else "bid")
        if side and quote["observed_at"] >= day:
            r = state.setdefault("range", dict(first=quote["observed_at"], high=side, low=side))
            r.update(high=fmt(max(D(side), D(r["high"]))), low=fmt(min(D(side), D(r["low"]))))
    original = verified_order(db, acct, pos)
    protected = d * (D(original["sl"]) - D(pos.anchor["open_price"])) >= 0
    sig.watch_quote(state, step, pos.anchor, quote, protected)
    if state.get("paused") or "eligible" not in state:
        if state.get("pending"):
            state["cancel"] = "PAUSED" if state.get("paused") else "BREAK_EVEN_REQUIRED"
        state["status"] = "paused" if state.get("paused") else "waiting_break_even"
        return
    state["status"] = "observing"
    if (
        policy.daily
        and day >= state["since"]
        and state.get("closed_day", -1) < day
        and not state.get("daily")
    ):
        binding = source(step, "D1")
        try:
            sample = candle_capture_bar(db, binding, prior(db, binding, day), at=at)
            if (
                not sample["bar"].get("complete")
                or not sample["bar"].get("source_confirmed")
                or sample["bar"].get("session_conflict")
                or sample["bar"]["end"] > day
            ):
                fail("ANALYSIS_INPUT_PENDING", "上一交易日尚未确认")
            sig.daily(
                state,
                step,
                dict(
                    current_bar_start=day,
                    current_bar_end=end,
                    reference_bar=sample["bar"],
                    atr14=sample["atr"],
                ),
                tick,
            )
            r = state.get("range")
            if not r or r["first"] > day + FRESH_MS:
                sig.finish(state, "daily", at, "DAY_COVERAGE_UNKNOWN")
        except CapabilityError as error:
            if error.code not in LIMITS:
                raise
            sig.finish(state, "daily", at, error.code)
    if state.get("daily") and not state.get("pending"):
        r = state.get("range")
        if r and any(
            crossed(step, policy.daily, {"bid": x, "ask": x}, state["daily"]["target"]["price"])
            for x in (r["low"], r["high"])
        ):
            sig.finish(state, "daily", at, "ENTRY_LEVEL_PASSED")
    if policy.once and state.get("started") and not state.get("once_done"):
        bars(db, step, "once", policy.once.timeframe, state, at, tick, cache)
    if policy.repeat:
        bars(db, step, "repeat", policy.repeat, state, at, tick, cache)
    # A chart crossing alone is not a broker fill. Stop adding tickets and
    # keep existing orders under supervision until positive broker evidence.
    if state.get("batch") and state.get("pending"):
        request = state["request"]
        if crossed(step,request["kind"],quote,state["pending"]["price"]):
            state["batch"]["hold"] = True
        if state["batch"].get("hold"):
            return
    candidate = sig.choose(state, step, at, spec.add_deadline)
    if candidate:
        if policy.initial_stop_v1:
            from .candle_stop import for_step
            locked = candidate["kind"]=="market"
            slot=state[candidate["mode"]]
            root=slot.get("frozen_stop") if locked else None
            if not root:
                close=locked and (candidate["mode"]!="once" or policy.once.confirmation!="intrabar")
                root=for_step(db,acct,step,at,signal_at=candidate["at"] if close else None)
                if locked:
                    slot["frozen_stop"]=root
            candidate=dict(candidate,target=dict(candidate["target"],sl=root["sl"]),stop_evidence=root)
            if state.get("pending") and D(state["pending"]["sl"])!=D(root["sl"]):
                state.setdefault("cancel","RESIZE")
        if state.get("batch") and state.get("pending") and D(state["pending"]["sl"]) != D(candidate["target"]["sl"]):
            state.setdefault("cancel", "RESIZE")
        state["candidate"] = candidate
        state["status"] = "ready"
    elif state.get("pending"):
        state["cancel"] = "OPPORTUNITY_ENDED"


def verified_expiration(snapshot, order, original, approved):
    """Invert EA UtcExpirationMillis using the same snapshot's server clock."""
    from .order_target import broker_offset

    actual = order.get("expiration")
    prior = original.get("expiration")
    from .broker_contract import minute_early

    if not actual or not prior or not approved or not (
        0 <= approved - prior < 60000 or minute_early(snapshot.get("identity", {}), approved, prior)
    ):
        return None
    offset = broker_offset(snapshot)
    if offset is None:
        return prior if actual == prior else None
    lag = snapshot["captured_at"] // 1000 + offset - snapshot["broker_clock"]
    # MT4 stores an integral minute. Never round a changed ticket down:
    # the recovered native minute must equal the one in the opening receipt.
    native = actual - lag * 1000
    if 0 <= lag <= 15 and native == prior // 60000 * 60000 and native <= approved:
        return native
    return prior if actual == prior else None


def unresolved_quantity(db, acct):
    """Bridge sync and management tick are separate transactions. Check both."""
    from .reconciliation import matches

    active = select(m.ConditionState).join(m.Plan, m.Plan.id == m.ConditionState.plan_id).where(
        m.Plan.account_id == acct.id, m.Plan.approved_version == m.ConditionState.version,
        m.ConditionState.evidence["opening"].as_string().is_not(None))
    for row in db.scalars(active):
        for state in row.evidence.get("batch", {}).get("legs", [row.evidence]):
            if state.get("partial"):
                return True
            opening = db.get(m.Command, state["opening"])
            if not opening or opening.account_id != acct.id:
                return True
            if opening.state != "succeeded":
                continue
            original = opening.result["order"]
            current = [o for o in acct.snapshot["orders"] if o["ticket"] == original["ticket"]]
            if (len(current) != 1 or not matches(original, current[0], command_id=opening.id)
                    or D(current[0]["lots"]) != D(state["request"]["lots"])
                    or any(o["ticket"] == original["ticket"] for o in acct.snapshot.get("history", []))):
                return True
    return False


def remainder_cancelled(anchor, order, history, remainder):
    """Balance the issued quantity with an exact residual cancellation and live or closed fill."""
    from .reconciliation import same_opening

    cancelled = [o for o in history if o["status"] == "cancelled"]
    closed = [o for o in history if o["status"] == "closed"]
    if len(cancelled) != 1 or D(cancelled[0]["lots"]) != remainder or len(history) != 1 + len(closed):
        return False
    if order and closed:
        return False
    facts = [order] if order else closed
    return (len(facts) == 1 and same_opening(anchor, facts[0])
            and facts[0]["order_type"] == anchor["order_type"]
            and D(facts[0]["open_price"]) == D(anchor["open_price"])
            and D(facts[0]["lots"]) == D(anchor["lots"]) and (not order or D(order["sl"]) > 0))


def partial_facts(db, acct, plan, state, opening, pos, order, history):
    """A cumulative fill can extend only the very same untouched MT4 ticket."""
    from .reconciliation import same_opening

    expected = D(state["request"]["lots"])
    anchor = pos.anchor
    known = D(anchor["lots"])
    if known >= expected:
        return
    if not order or pos.status != "open":
        return
    from .handoff import expected_position

    current = D(order["lots"])
    grant = owner(db, acct, pos.id)
    if (not grant or grant.plan_id != plan.id or grant.version != plan.approved_version
            or pos.ticket != order["ticket"] or not same_opening(anchor, order)
            or order["status"] != "position" or order["order_type"] != anchor["order_type"]
            or D(order["open_price"]) != D(anchor["open_price"])
            or D(order["sl"]) <= 0 or D(pos.remaining_lots) != known
            or not known < current <= expected
            or (history and not remainder_cancelled(order, order, history, expected - current))
            or not state.get("partial") or acct.snapshot.get("history_truncated")
            or db.scalar(select(m.Command.id).where(
                m.Command.account_id == acct.id, m.Command.state.in_(ACTIVE | {"succeeded"}),
                m.Command.payload["action"].as_string() == "close",
                m.Command.payload["ticket"].as_string() == pos.ticket).limit(1))):
        return
    protection = expected_position(db, acct, pos)
    if any(D(order[k]) != D(protection[k]) for k in ("sl", "tp")):
        return
    # The original receipt and PositionOrder remain immutable. Count the
    # cumulative volume once without creating a second assignment or tier.
    from .events import event
    child = fact(db, plan, opening.step_id)
    if not child or child.evidence.get("position_id") != pos.id:
        return
    event(db, acct, "scale_fill_extended", dict(ticket=pos.ticket, previous_lots=fmt(known),
          used_lots=fmt(current), version=plan.approved_version), plan_id=plan.id,
          command_id=opening.id, key=f"scale-fill:{opening.id}:{fmt(current)}")
    pos.anchor = {**anchor, "lots": order["lots"], "scale_extended": True}
    pos.remaining_lots = order["lots"]
    child.evidence = {**child.evidence, "anchor": pos.anchor}
    db.flush()


def settle(db, acct, plan, step, state, at):
    """A missing pending ticket is not cancellation evidence."""
    if not state.get("command"):
        return
    cmd = db.get(m.Command, state["command"])
    if cmd.account_id != acct.id or cmd.plan_id != plan.id or cmd.version != plan.approved_version:
        fail("MANAGEMENT_CONFLICT", "加仓指令归属不符")
    if cmd.state == "accepted" and cmd.generation is None and cmd.payload["action"] == "cancel":
        from .reconciliation import matches
        opening = db.get(m.Command, state["opening"])
        snap = acct.snapshot
        if (opening and opening.state == "succeeded" and opening.plan_id == plan.id
                and opening.account_id == acct.id and snap.get("complete") and snap.get("broker_online")
                and not snap.get("errors") and not snap.get("reconcile_next_snapshot")
                and any(o["ticket"] == cmd.payload["ticket"] and o["status"] == "position"
                        and matches(opening.result["order"], o, command_id=opening.id)
                        for o in snap["orders"])):
            from .events import event
            cmd.state, cmd.updated_at = "expired", at
            event(db, acct, "command_expired", {"reason": "filled_before_cancel"},
                  command_id=cmd.id, plan_id=plan.id)
            state["command"] = opening.id
            cmd = opening
            db.flush()
    if cmd.state in ACTIVE:
        fail("DEPENDENCY_PENDING", "加仓指令待核对")
    request = state["request"]
    mode = request["mode"]
    action = cmd.payload["action"]
    if cmd.state != "succeeded":
        if (request.get("batch") and cmd.generation is None and
                (action=="modify" or action=="cancel" and request.get("cancel") in {"BATCH_ENDED","RESIZE"})
                and (cmd.result or {}).get("code") in {"DEPENDENCY_PENDING","ADD_LIMIT"}):
            state["command"]=state["opening"]
            state.pop("cancel",None)
            return settle(db,acct,plan,step,state,at)
        state.pop("command")
        if (action == "modify" and cmd.generation is None and state.get("paused")
                and state.get("pending") and state.get("opening")):
            state.update(command=state["opening"], cancel="PAUSED")
            return settle(db, acct, plan, step, state, at)
        if action != "open":
            state["command"] = state["opening"]
            state["cancel"] = "AMEND_REJECTED"
            state["interrupted"] = True
            plan.state = "paused_entries"
            fail("RECONCILIATION_REQUIRED", "原挂单待核实")
        sig.finish(state, mode, at, "REJECTED" if cmd.state == "rejected" else "EXPIRED")
        if cmd.state == "rejected":
            reason = (cmd.result or {}).get("reason", "")
            if reason.startswith("MT4 error ") and reason[10:].isdigit():
                state["last_result"]["broker_error"] = reason[10:]
        state.pop("request", None)
        state.pop("opening", None)
        state.pop("cancel", None)
        return
    snap = acct.snapshot
    if (
        not snap.get("complete")
        or snap.get("errors")
        or snap.get("reconcile_next_snapshot")
        or not snap.get("broker_online")
    ):
        fail("DEPENDENCY_PENDING", "等待券商快照核对加仓")
    opening = db.get(m.Command, state["opening"])
    original = opening.result["order"]
    ticket = original["ticket"]
    from .reconciliation import matches

    order = next((o for o in snap["orders"] if o["ticket"] == ticket), None)
    if order and not matches(original, order, command_id=opening.id):
        fail("TICKET_CONFLICT", "加仓票据身份待核对")
    if order and order["status"] == "pending":
        if state.get("partial"):
            fail("RECONCILIATION_REQUIRED", "部分成交后同票状态异常")
        if at >= request["deadline"]:
            state["cancel"] = "EXPIRED"
        if action == "cancel":
            fail("DEPENDENCY_PENDING", "等待撤单后快照")
        expected = cmd.result["order"]
        expiry = verified_expiration(snap, order, original, opening.payload.get("pending_until"))
        state["pending"] = dict(
            mode=mode,
            ticket=ticket,
            lots=order["lots"],
            price=order["open_price"],
            sl=order["sl"],
            deadline=expiry,
        )
        if order_hash(order) != order_hash(expected) or expiry is None:
            state["cancel"] = "PENDING_CHANGED"
            fail("PROTECTION_CHANGED", "加仓挂单已变动")
        return
    pos = db.scalar(
        select(m.Position).where(
            m.Position.account_id == acct.id, m.Position.origin_key == opening.id
        )
    )
    # An unrecognized same-ticket record is conflicting evidence, never
    # proof that the recognized cancellation is the only outcome.
    history = [o for o in snap.get("history", []) if o["ticket"] == ticket]
    if any(not matches(original, o, command_id=opening.id) for o in history):
        fail("RECONCILIATION_REQUIRED", "同票历史身份冲突，保留加仓预占")
    if not pos and not order and any(o["status"] == "closed" for o in history):
        from .positions import fill
        from .reconciliation import inventory

        closed = next(o for o in history if o["status"] == "closed")
        remainder = D(request["lots"]) - D(closed["lots"])
        split_history = (0 < remainder < D(request["lots"]) and not snap.get("history_truncated")
                         and closed.get("open_time") and closed["order_type"] in {"buy", "sell"}
                         and remainder_cancelled(closed, None, history, remainder))
        if ticket not in inventory([opening], snap)[3] and (len(history) == 1 or split_history):
            fill(db, opening, {**closed, "status": "position"}, snapshot=snap)
            pos = db.scalar(
                select(m.Position).where(
                    m.Position.account_id == acct.id, m.Position.origin_key == opening.id
                )
            )
            if pos:
                pos.status = "closed"
                pos.remaining_lots = "0"
                grant = owner(db, acct, pos.id)
                if grant:
                    grant.ended_at = at
    if pos:
        if not order and pos.status != "closed":
            fail("DEPENDENCY_PENDING", "等待加仓成交快照")
        partial_facts(db, acct, plan, state, opening, pos, order, history)
        anchor = pos.anchor
        remainder = D(request["lots"]) - D(anchor["lots"])
        if remainder > 0:
            # A pending order may have become a smaller position. Its unused
            # volume stays reserved until the original ticket balances.
            cancelled = (not snap.get("history_truncated")
                         and remainder_cancelled(anchor, order, history, remainder))
            if not cancelled:
                state.pop("pending", None)
                state.pop("cancel", None)
                state.update(partial=dict(remaining=fmt(remainder),
                             risk=fmt(D(request["risk"]) * remainder / D(request["lots"]))),
                             interrupted=True, reason="PARTIAL_FILL", status="needs_review")
                if plan.state == "active":
                    plan.state = "paused_entries"
                if state.get("last_fill", {}).get("lots") == anchor["lots"]:
                    return
            else:
                state.pop("partial", None)
        else:
            state.pop("partial", None)
        when = anchor.get("filled_at_utc")
        if when is not None:
            state["filled_day"] = capture_period(when, "D1", step.condition.market.calendar)[0]
        d = sig.direction(step)
        price = D(anchor["open_price"])
        stop_at = step.condition.scale.stop_at
        violation = boundary(d, price, D(request["last"]), D(request["gap"]), D(stop_at or 0))
        if (
            violation
            or D(anchor["lots"]) != D(request["lots"])
            or not when
            or when >= request["deadline"]
            or D(anchor["sl"]) <= 0
            or state.get("stopped")
            or state.get("cancel")
            or ticket in snap.get("protection_conflicts", {})
        ):
            state["interrupted"] = True
            state["reason"] = "PARTIAL_FILL" if state.get("partial") else violation or "FILL_REVIEW"
            if plan.state == "active":
                plan.state = "paused_entries"
        # Even when cancellation lost a race, the fill consumes the approved
        # allocation. Observation may remain paused until a human reviews it.
        ref = db.get(m.Position, state["reference"])
        if not ref or ref.account_id != acct.id or ref.group_id != pos.group_id:
            fail("RECONCILIATION_REQUIRED", "加仓参考持仓和成交归属待核对")
        stats = progress(db, acct, db.get(m.TradingGroup, pos.group_id),
                         {**ref.anchor, "position_id": ref.id}, d)
        state.update(count=stats["count"], used_lots=fmt(stats["used"]),
                     index=stats["index"], last=fmt(stats["last"]))
        sig.finish(state, mode, at, "FILLED")
        state["last_fill"] = dict(
            id=pos.id,
            alias=opening.step_id,
            ticket=ticket,
            at=when,
            lots=anchor["lots"],
            price=anchor["open_price"],
        )
        if state.get("partial"):
            return
    elif not order:
        cancelled = (cmd.result or {}).get("order") if action == "cancel" else None
        if not cancelled and len(history) == 1:
            cancelled = history[0]
        if (
            not cancelled or cancelled["status"] != "cancelled"
            or not matches(original, cancelled, command_id=opening.id)
            or D(cancelled["lots"]) != D(original["lots"])
            or any(o["status"] != "cancelled" or D(o["lots"]) != D(original["lots"]) for o in history)
        ):
            fail("RECONCILIATION_REQUIRED", "加仓撤单身份或数量待核对")
        if (
            state.get("cancel") == "PAUSED"
            and mode == "once"
            and not state.get("once", {}).get("frozen")
        ):
            state.pop("once", None)
        elif sig.rollover_allowed(state, step, request, at):
            state["last_result"] = dict(mode=mode, at=at, reason="DAY_ROLLOVER")
        elif state.get("cancel") not in {"CATCH_UP", "RESIZE"}:
            sig.finish(state, mode, at, state.get("cancel", "EXPIRED"))
    else:
        fail("RECONCILIATION_REQUIRED", "等待加仓成交或撤销证据")
    for k in ("command", "request", "opening", "pending", "cancel"):
        state.pop(k, None)


def base(step):
    i = step.intent
    return dict(
        symbol=i.symbol,
        rule_version=i.rule_version,
        max_spread=i.max_spread,
        max_deviation=i.max_deviation,
        max_loss_usd=i.max_loss_usd,
    )


def validate(db, acct, plan, spec, step, state, request, payload, at):
    from .references import check_approval

    check_approval(db, spec.model_dump())
    check_pending_window(acct.identity, payload, at)
    if step.condition.scale.initial_stop_v1 or request.get("batch"):
        if "resize_cursor" in request:
            from .candle_pending import verify_gap
            if request["kind"]=="market":
                fail("CAPTURE_EVIDENCE_GAP","撤换过程中触发，需核对加仓")
            verify_gap(acct,payload,request["resize_cursor"],at)
    if step.condition.scale.initial_stop_v1:
        from .candle_stop import check_distance, for_step
        if request["kind"]!="market" and D(for_step(db,acct,step,at)["sl"])!=D(payload["sl"]):
            fail("PROTECTION_DISTANCE","加仓参考止损已变化")
        check_distance(step.condition.scale.initial_stop_v1,{**base(step),"order_type":step.intent.order_type,**payload},contract(acct,step.intent))
    if plan.state != "active" or state.get("stopped") or state.get("paused") or state.get("cancel"):
        fail("ENTRIES_PAUSED", "加仓已停止")
    if at >= min(spec.add_deadline, request["deadline"]):
        fail("ADD_EXPIRED", "加仓窗口已结束")
    pos = reference(db, acct, plan, step)
    if not pos or pos.group_id != state["group"]:
        fail("MANAGEMENT_CONFLICT", "加仓依据已变化")
    if acct.snapshot.get("protection_conflicts"):
        fail("PROTECTION_CHANGED", "先核对持仓保护")
    d = sig.direction(step)
    intent = step.intent
    policy = step.condition.scale
    group = db.get(m.TradingGroup, pos.group_id)
    budget = dict(
        max_adds=spec.max_adds, group_budget_usd=spec.group_budget_usd, total_lots=policy.total_lots
    )
    if group.budget != budget or group.adds != request["count"]:
        fail("GROUP_BUDGET_CHANGED", "组额度或已用次数变化")
    rule = contract(acct, intent)
    q = acct.snapshot["quotes"].get(intent.symbol)
    if not q or not 0 <= at - q["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE", "等待执行报价")
    live = market(db, acct, step, at)
    if policy.stop_at and d * (sig.held_price(live, d) - D(policy.stop_at)) >= 0:
        fail("STOP_PRICE", "触及停止加仓价")
    side = "ask" if d > 0 else "bid"
    delta = D(intent.max_deviation)
    if live["observed_at"] < state.get("observed", 0) or (
        policy.stop_at and live["observed_at"] - state.get("observed", at) > FRESH_MS
    ):
        fail("QUOTE_STALE", "加仓观察不连续")
    if not live.get(side) or abs(D(live[side]) - D(q[side])) > delta:
        fail("QUOTE_STALE", "自建行情与执行价不一致")
    original = verified_order(db, acct, pos)
    if step.requires_break_even and d * (D(original["sl"]) - D(pos.anchor["open_price"])) < 0:
        fail("BREAK_EVEN_REQUIRED", "原仓未保本")
    members = list(
        db.scalars(
            select(m.Position).where(
                m.Position.account_id == acct.id,
                m.Position.group_id == group.id,
                m.Position.status != "closed",
            )
        )
    )
    tickets = {verified_order(db, acct, p)["ticket"] for p in members}
    if any(
        not (grant := owner(db, acct, p.id))
        or grant.plan_id != plan.id
        or grant.version != plan.approved_version
        for p in members
    ):
        fail("MANAGEMENT_CONFLICT", "交易组持仓管理权限已变化")
    reserved_risk = D(0)
    # Unknown disappearance is not released collateral, even across groups.
    for reservation in db.scalars(select(m.ConditionState).join(m.Plan,m.Plan.id==m.ConditionState.plan_id).where(
            m.Plan.account_id==acct.id,m.Plan.approved_version==m.ConditionState.version,
            m.ConditionState.evidence["opening"].as_string().is_not(None))):
        other=reservation.evidence
        if not other.get("command") or (reservation.plan_id, reservation.step_id)==(plan.id,step.id):
            continue
        reserved_risk += D(other.get("reservation",{}).get("unsent_risk",0))
        ticket=(other.get("pending") or {}).get("ticket")
        if (group.id==other.get("group") or not ticket or
                not any(o["ticket"]==ticket and o["status"]=="pending" for o in acct.snapshot["orders"])):
            fail("DEPENDENCY_PENDING","其他加仓单的预占尚未核实")
    authorized = scale_parts.validate(db,acct,plan,spec,step,state,request,payload,rule,tickets)
    total, grouped = exposure(acct, tickets, at)
    total += reserved_risk
    replacing = state.get("pending")
    if replacing:
        old = next((o for o in acct.snapshot["orders"] if o["ticket"] == replacing["ticket"]), None)
        if not old or old["status"] != "pending" or payload.get("ticket") != old["ticket"]:
            fail("POSITION_CHANGED", "旧挂单状态已改变")
        opening = db.get(m.Command, state["opening"])
        expiration = verified_expiration(
            acct.snapshot, old, opening.result["order"], opening.payload.get("pending_until")
        )
        if not expiration or expiration != replacing["deadline"] or at >= expiration:
            fail("PROTECTION_CHANGED", "原挂单期限待核实")
        total -= exposure(acct, {old["ticket"]}, at)[1]
    lots = D(request["lots"])
    stats = progress(db, acct, group, {**pos.anchor, "position_id": pos.id}, d)
    sizes = allocation(policy, rule, D(pos.anchor["lots"]), spec.max_adds, d, **stats)
    expected = sizes["once" if request["mode"] == "once" else "next_lots"]
    if (
        lots <= 0
        or not expected
        or D(expected) != authorized
        or authorized > D(sizes["available_lots"])
        or not sizes["available_count"]
    ):
        fail("ADD_LIMIT", "档位或累计额度不足")
    price = D(payload["price"])
    market_order = request["kind"] == "market"
    if market_order:
        signal = request["signal"]
        if max(abs(price-D(signal["center"])),abs(D(q[side])-D(signal["center"]))) + delta > D(".3") * D(signal["atr"]):
            fail("CHASE_LIMIT", "超出追入范围")
    else:
        flag = (
            "pending_expiry_v1"
            if request["kind"] == "stop" and d < 0
            else "split_pending_expiry_v1"
        )
        if not all(
            acct.snapshot.get(k)
            for k in (flag, "pending_expiry_receipt_v1", "pending_fill_identity_v1")
        ):
            fail("PENDING_EXPIRY_UNVERIFIED", "无法核实挂单到期")
        if crossed(step, request["kind"], q, price) or crossed(step, request["kind"], live, price):
            fail("ENTRY_LEVEL_PASSED", "挂单目标已被触及")
    reason = boundary(
        d,
        price,
        stats["last"],
        D(sizes["gap"]),
        D(policy.stop_at or 0),
        delta if market_order else D(0),
    )
    if reason:
        fail(reason, "价格间距或停止边界不满足")
    adverse = price + d * delta if market_order else price
    loss = (
        d
        * (adverse - D(payload["sl"]))
        * lots
        * usd_tick_value(acct, rule, at)
        / D(rule["tick_size"])
    )
    incremental = scale_parts.incremental_lots(request,state)
    if request.get("batch"):
        loss,whole,additional=scale_parts.batch_costs(acct,request,state,intent.symbol,loss/lots,at)
    else:
        if policy.initial_stop_v1:
            from .opening_policy import commission_rate, fee_usd
            loss+=fee_usd(acct,{"fee_per_lot":commission_rate(acct,intent.symbol)},lots,at)
        whole,additional=loss,loss
    if policy.initial_stop_v1 or request.get("batch"):
        if D(rule["margin_per_lot"])<=0 or D(acct.snapshot["free_margin"])<incremental*D(rule["margin_per_lot"]):
            fail("MARGIN_LIMIT","加仓可用保证金不足")
    if loss <= 0 or whole > D(intent.max_loss_usd):
        fail("RISK_LIMIT", "加仓风险超出单笔授权")
    if additional + grouped > D(spec.group_budget_usd) or additional + total > D(spec.max_account_risk_usd):
        fail("GROUP_RISK_LIMIT", "组或账户风险额度不足")
    if market_order:
        from .equity import check_change
        from .schemas import Action

        check_change(acct, Action.model_validate(payload), None, adverse, rule, at)
    return fmt(loss)


def conflict(db, plan, spec, step):
    reduction = False
    scope = {step.trigger}
    if spec.positions and (pid := spec.positions.get(step.trigger)):
        ref = db.get(m.Position, pid)
        if ref and ref.account_id == plan.account_id:
            # Reassigned scale fills have explicit aliases in a later revision.
            added = set(db.scalars(
                select(m.Position.id)
                .join(m.RuleRun, m.RuleRun.command_id == m.Position.origin_key)
                .where(
                    m.Position.id.in_(list(spec.positions.values())),
                    m.Position.group_id == ref.group_id,
                    m.Position.account_id == plan.account_id,
                    m.RuleRun.account_id == plan.account_id,
                    m.RuleRun.target_id == ref.group_id,
                    m.RuleRun.position_id != m.Position.id,
                )
            ))
            scope.update(alias for alias, key in spec.positions.items() if key in added)
    for other in spec.steps:
        targets = other.targets or [other.intent.position_step]
        if other.module != "exit" or not (
            scope.intersection(targets) or other.id in step.condition.scale.flatten
        ):
            continue
        row = fact(db, plan, other.id)
        e = row.evidence if row else {}
        part = e.get("portion") or {}
        full = other.intent.close_remaining or part and part["number"] >= part["count"]
        if any(e.get(k) for k in ("exit_signal", "flat_signal", "exit_triggered", "portion")):
            if full:
                return "FLATTEN"
            if not e.get("consumed"):
                reduction = True
    return "REDUCTION" if reduction else None


def collect(db, acct, plans, at):
    from .schemas import PlanSpec

    cache = {}
    jobs = []
    for plan in plans:
        if plan.state not in {"active", "paused_entries", "expiring", "expired"}:
            continue
        rev = db.get(m.Revision, (plan.id, plan.approved_version))
        if not rev or not any((x.get("condition") or {}).get("scale") for x in rev.spec["steps"]):
            continue
        spec = PlanSpec.model_validate(rev.spec)
        for step in spec.steps:
            if not step.condition.scale:
                continue
            row = fact(db, plan, step.id)
            state = deepcopy(row.evidence) if row else {}
            if plan.state == "expired" and not state.get("command"):
                continue
            state.pop("candidate", None)
            state.pop("reason", None)
            gate = db.get(m.PlanControl,plan.id)
            paused = plan.state != "active" or bool(gate and (gate.facts.get("add") or gate.facts.get("add_rules", {}).get(step.rule_id if step else None)))
            if state.get("paused") and not paused and state.get("gap_since"):
                plan.state = "paused_entries"
                paused = True
            if state.get("paused") and not paused:
                sig.resume(state, at)
                state.pop("interrupted", None)
            state["paused"] = paused
            reason = conflict(db, plan, spec, step)
            if reason == "FLATTEN" or at >= spec.add_deadline:
                sig.stop(state, reason or "ADD_EXPIRED", at)
            if state.get("command") and not state.get("partial") and (reason or paused or state.get("stopped")):
                state.setdefault("cancel", reason or "STOPPED")
            try:
                if state.get("command"):
                    try:
                        live = market(db, acct, step, at)
                        d = sig.direction(step)
                        if step.condition.scale.stop_at and d * (
                            sig.held_price(live, d) - D(step.condition.scale.stop_at)
                        ) >= 0:
                            sig.stop(state, "STOP_PRICE", at)
                            state["cancel"] = "STOP_PRICE"
                    except CapabilityError as exc:
                        if at - state.get("observed", at) > FRESH_MS:
                            state.update(
                                cancel="COVERAGE_UNKNOWN",
                                gap_since=state.get("observed"),
                                reason=exc.code,
                            )
                            plan.state = "paused_entries"
                if state.get("batch"):
                    scale_parts.settle_all(db, acct, plan, step, state, at)
                else:
                    settle(db, acct, plan, step, state, at)
                if (
                    state.get("pending")
                    or state.get("last_fill")
                    and state.get("last_result", {}).get("at") == at
                ):
                    audit_exposure(db, acct, plan, spec, step, state, at)
                batch=state.get("batch",{})
                if batch.get("triggered") or batch.get("sealed"):
                    reference(db, acct, plan, step)
                elif not state.get("stopped") and not state.get("interrupted"):
                    observe(db, acct, plan, spec, step, state, at, cache)
                if reason and state.get("candidate"):
                    sig.finish(state, state["candidate"]["mode"], at, reason)
                if state.get("pending"):
                    if state.get("stopped"):
                        state["cancel"] = state["stopped"]["reason"]
                    elif state.get("candidate", {}).get("kind") == "market":
                        state["cancel"] = "CATCH_UP"
                    state["status"] = "canceling" if state.get("cancel") else "pending"
            except CapabilityError as error:
                state["reason"] = error.code
                state["status"] = "waiting" if error.code in WAIT else "needs_review"
                if step.condition.scale.initial_stop_v1 and state.get("pending") and error.code in {"ANALYSIS_INPUT_PENDING","SOURCE_BINDING_CHANGED","QUOTE_STALE"}:
                    state.setdefault("cancel","RESIZE")
                if error.code in {"POSITION_CLOSED", "MANAGEMENT_CONFLICT"}:
                    sig.stop(state, error.code, at)
                    if state.get("pending"):
                        state["cancel"] = error.code
                elif error.code not in WAIT:
                    if error.code == "SOURCE_BINDING_CHANGED" and state.get("pending") and step.condition.scale.initial_stop_v1:
                        sig.stop(state, error.code, at)
                        state["cancel"] = error.code
                    else:
                        state["interrupted"] = error.code != "PROTECTION_CHANGED"
                    plan.state = "paused_entries"
            if state.get("stopped") and not state.get("command"):
                state["status"] = "stopped"
            store(db, acct, plan, step, state)
            jobs.append((plan, spec, step, state))
    return jobs


def issue(db, acct, plan, spec, step, state, at):
    from .commands import register

    pending = state.get("pending")
    candidate = state.get("candidate")
    cancel = state.get("cancel")
    if (
        state.get("interrupted")
        or (state.get("command") and not pending)
        or plan.state not in {"active", "paused_entries", "expiring"}
    ):
        return
    if pending:
        live = next((o for o in acct.snapshot["orders"] if o["ticket"] == pending["ticket"]), None)
        if (
            not live
            or live["status"] != "pending"
            or db.get(m.Command, state["command"]).state != "succeeded"
        ):
            return
        payload = dict(base(step), ticket=live["ticket"], expected_order_hash=order_hash(live))
    if pending and cancel:
        payload.update(action="cancel")
        request = dict(state["request"], cancel=cancel)
        if (step.condition.scale.initial_stop_v1 or request.get("batch")) and cancel=="RESIZE":
            from .candle_pending import cursor
            state.setdefault("resize_cursor",cursor(acct,step.intent.symbol))
            if request.get("batch"):
                state.setdefault("resize_batch", request["batch"])
            state["resize_for"] = [request["mode"], request["opportunity"]]
        deadline = at + 30000
    else:
        if not candidate or cancel or state.get("reason") or plan.state != "active":
            return
        sizes = state["sizes"]
        mode = candidate["mode"]
        lots = sizes["once" if mode == "once" else "next_lots"]
        if not lots or D(lots) <= 0:
            sig.finish(state, mode, at, "LOT_STEP")
            return
        request = dict(
            candidate,
            parent=step.id,
            last=state["last"],
            count=state["count"],
            index=state["index"],
            gap=sizes["gap"],
            lots=lots,
        )
        if parts(spec,step.condition.scale):
            batch_id=digest([acct.id,state["group"],plan.id,plan.approved_version,step.rule_id,
                             mode,candidate["opportunity"],state.get("seq",0)])
            if state.get("resize_for")==[mode,candidate["opportunity"]]:
                batch_id=state.get("resize_batch",batch_id)
            if not scale_parts.prepare(spec,step,state,request,contract(acct,step.intent),batch_id):
                return
            pending=state.get("pending")
            lots=request["lots"]
            if pending:
                live=next(o for o in acct.snapshot["orders"] if o["ticket"]==pending["ticket"])
                payload=dict(base(step),ticket=live["ticket"],expected_order_hash=order_hash(live))
        target = candidate["target"]
        price, sl = target["price"], target["sl"]
        deadline = candidate["deadline"]
        if pending:
            if D(price) == D(pending["price"]) and D(sl) == D(pending["sl"]):
                return
            # MT4 keeps the original expiration on a price amendment.
            deadline = min(deadline, state["request"]["deadline"], pending["deadline"])
            request["deadline"] = deadline
            payload.update(action="modify", price=price, sl=sl)
        else:
            order_type = step.intent.order_type
            payload = base(step)
            if candidate["kind"] == "market":
                quote = acct.snapshot["quotes"].get(step.intent.symbol)
                if not quote:
                    fail("QUOTE_STALE", "等待执行报价")
                price = quote["ask" if order_type == "buy" else "bid"]
            else:
                order_type += "_" + candidate["kind"]
                deadline = deadline // 60000 * 60000
                if deadline <= at:
                    if state.get("batch"):
                        scale_parts.project(state,state["batch"]["legs"][0])
                        state["cancel"]="EXPIRED"
                    sig.finish(state, mode, at, "EXPIRED")
                    return
                payload["pending_until"] = deadline
                request["deadline"] = deadline
            payload.update(action="open", price=price, sl=sl, order_type=order_type, lots=lots)
        if "resize_cursor" in state:
            if state.get("resize_for") in (None, [mode, candidate["opportunity"]]):
                request["resize_cursor"] = state["resize_cursor"]
        request["risk"] = validate(db, acct, plan, spec, step, state, request, payload, at)
    seq = state.get("seq", 0) + 1
    key = (
        "si_"
        + digest(
            [
                acct.id,
                state["group"],
                plan.id,
                plan.approved_version,
                step.rule_id,
                request["mode"],
                request["opportunity"],
                seq,
            ]
        )[:32]
    )
    cmd = register(
        db,
        acct,
        plan,
        spec,
        step,
        payload,
        at=at,
        request_id=key,
        command_step=key,
        intent_hash=digest(payload),
        deadline=deadline,
        evidence=dict(scale=request),
    )
    state.update(
        command=cmd.id, seq=seq, request=request, status="canceling" if cancel else "submitted"
    )
    if not pending:
        state["opening"] = cmd.id
        state.pop("resize_cursor",None)
        state.pop("resize_for", None)
        state.pop("resize_batch", None)
    scale_parts.save(state)
    return cmd


def send(db, acct, jobs):
    for plan, spec, step, current in sorted(
        jobs,
        key=lambda x: (
            not x[-1].get("cancel"),
            (x[-1].get("candidate") or {}).get("at", 2**63),
            x[2].priority,
            x[2].rule_id or x[2].id,
        ),
    ):
        state = deepcopy(current)
        try:
            cmd = issue(db, acct, plan, spec, step, state, now_ms())
        except CapabilityError as error:
            state = deepcopy(current)
            state["reason"] = error.code
            if error.code in LIMITS | {"CHASE_LIMIT"} and state.get("candidate"):
                sig.finish(state, state["candidate"]["mode"], now_ms(), error.code)
                state["status"] = "skipped"
                if state.get("pending"):
                    state["cancel"] = error.code
            elif error.code in WAIT:
                state["status"] = "waiting"
            else:
                state.update(status="needs_review", interrupted=True)
                plan.state = "paused_entries"
            cmd = None
        store(db, acct, plan, step, state)
        if cmd:
            return True
    return False


def verify(db, acct, cmd, run):
    request = run.evidence["scale"]
    plan = db.get(m.Plan, cmd.plan_id)
    row = fact(db, plan, request["parent"])
    if (
        not row
        or row.evidence.get("command") != cmd.id
        or row.evidence.get("request") != request
        or run.plan_id != plan.id
        or run.version != cmd.version
    ):
        fail("MANAGEMENT_CONFLICT", "加仓机会已变更")
    state = row.evidence
    if request.get("batch"):
        batch = state.get("batch",{})
        if batch.get("id") != request["batch"] or not any(
            leg["command"]==cmd.id and leg["request"]==request and leg["opening"]==state["opening"]
            for leg in batch.get("legs",[])
        ):
            fail("MANAGEMENT_CONFLICT","加仓分票归属已变化")
        if cmd.payload["action"]!="cancel" or request.get("cancel") in {"BATCH_ENDED","RESIZE"}:
            scale_parts.require_untriggered(db,acct,state)
    if cmd.payload.get("ticket"):
        opening = db.get(m.Command, state["opening"])
        if (
            opening.plan_id != plan.id
            or opening.version != cmd.version
            or opening.account_id != acct.id
            or opening.result["order"]["ticket"] != cmd.payload["ticket"]
            or state["pending"]["ticket"] != cmd.payload["ticket"]
        ):
            fail("POSITION_CHANGED", "原挂单已变更")
    return state


def dispatch(db, acct, cmd, spec):
    run = db.scalar(
        select(m.RuleRun).where(m.RuleRun.account_id == acct.id, m.RuleRun.command_id == cmd.id)
    )
    if not run or "scale" not in run.evidence:
        return False
    state = verify(db, acct, cmd, run)
    request = run.evidence["scale"]
    plan = db.get(m.Plan, cmd.plan_id)
    step = next(
        (
            s
            for s in spec.steps
            if s.id == request["parent"] and s.condition.scale and s.rule_id == run.rule_id
        ),
        None,
    )
    gate = db.get(m.PlanControl,plan.id)
    if gate and (gate.facts.get("add") or gate.facts.get("add_rules", {}).get(step.rule_id if step else None)) and cmd.payload["action"]!="cancel":
        fail("ENTRIES_PAUSED","加仓已暂停")
    if not step or conflict(db, plan, spec, step):
        fail("MANAGEMENT_CONFLICT", "平仓优先或加仓授权已变化")
    validate(db, acct, plan, spec, step, state, request, cmd.payload, now_ms())
    return True


def expand(db, acct, plan, spec):
    """Materialize authorized child rules without mutating the signed revision."""
    if spec.touch:
        from .touch import expand as expand_touch
        spec=expand_touch(db,plan,spec)
    parents = {s.id: s.condition.scale for s in spec.steps if s.condition.scale}
    if not any(p.protect or p.flatten for p in parents.values()):
        return spec
    spec = spec.model_copy(deep=True)
    originals = {s.id: s for s in spec.steps}
    # Once a group exit starts, keep its routing even after the first ticket closes.
    for policy in parents.values():
        for key in policy.flatten:
            row = fact(db, plan, key)
            if row and row.evidence.get("exit_triggered") and row.evidence.get("targets"):
                rule = originals[key]
                rule.trigger = rule.trigger or rule.intent.position_step
                rule.targets = [item["alias"] for item in row.evidence["targets"]]
                rule.exit_scope = "selected_positions"
    children = db.execute(
        select(m.Position, m.Command, m.RuleRun, m.Assignment)
        .join_from(m.Position, m.Command, m.Command.id == m.Position.origin_key)
        .join_from(m.Command, m.RuleRun, m.RuleRun.command_id == m.Command.id)
        .join_from(m.Position, m.Assignment, m.Assignment.position_id == m.Position.id)
        .where(
            m.Position.account_id == acct.id,
            m.Command.plan_id == plan.id,
            m.Command.version == plan.approved_version,
            m.Assignment.plan_id == plan.id,
            m.Assignment.version == plan.approved_version,
            m.Assignment.ended_at.is_(None),
            m.Position.status == "open",
        )
        .order_by(m.Command.id)
    )
    for pos, cmd, run, grant in children:
        request = run.evidence.get("scale")
        if not request or not (policy := parents.get(request["parent"])):
            continue
        alias = cmd.step_id
        spec.positions[alias] = pos.id
        for key in policy.protect:
            rule = originals[key].model_copy(deep=True)
            rule.id = "sp_" + digest([rule.id, pos.id])[:32]
            rule.rule_id = "sp_" + digest([rule.rule_id, pos.id])[:32]
            rule.intent.position_step = alias
            spec.steps.append(rule)
        for key in policy.flatten:
            rule = originals[key]
            row = fact(db, plan, key)
            e = row.evidence if row else {}
            frozen = e.get("scale_scope", {})
            if any(e.get(k) for k in ("exit_signal", "flat_signal", "exit_triggered", "consumed")):
                if (
                    frozen.get(alias, {}).get("id") != pos.id
                    or frozen[alias]["generation"] != grant.generation
                ):
                    continue
            if alias in rule.targets:
                continue
            root = rule.trigger or rule.intent.position_step
            rule.trigger = root
            rule.targets = [*(rule.targets or [root]), alias]
            rule.exit_scope = "selected_positions"
    return spec


def freeze_scope(db, acct, plan, step, hit):
    scope = {}
    for alias in step.targets:
        row = fact(db, plan, alias)
        if not row or not (pid := row.evidence.get("position_id")):
            continue
        grant = owner(db, acct, pid)
        if (
            grant
            and grant.plan_id == plan.id
            and grant.version == plan.approved_version
            and grant.started_at <= hit["observed_at"]
        ):
            scope[alias] = dict(id=pid, generation=grant.generation, version=grant.version)
    return scope


def control(db, acct, plan, spec, action, at, *, scope_only=False, rule_id=None, exclude=()):
    for step in spec.steps:
        if not step.condition.scale or (rule_id and step.rule_id != rule_id) or step.rule_id in exclude:
            continue
        row = fact(db, plan, step.id)
        state = deepcopy(row.evidence) if row else {}
        if action == "activate":
            if plan.state == "active" and not scope_only:
                continue
            if state.get("command"):
                fail("RECONCILIATION_REQUIRED", "请先核实原加仓指令和挂单")
            if state.get("gap_since"):
                fail("RECONCILIATION_REQUIRED", "停止价观察中断，请调整并重新审阅授权")
            sig.resume(state, at)
            state.pop("eligible", None)
            state["observed"] = at
            state.pop("gap_since", None)
            state.update(paused=False, interrupted=False, status="observing")
        else:
            state.update(paused=True, paused_at=at, status="paused")
            if state.get("command"):
                state["cancel"] = "PAUSED"
        store(db, acct, plan, step, state)


def audit_exposure(db, acct, plan, spec, step, state, at):
    pending = state.get("pending")
    tickets = {
        p.ticket
        for p in db.scalars(
            select(m.Position).where(
                m.Position.account_id == acct.id,
                m.Position.group_id == state["group"],
                m.Position.status != "closed",
            )
        )
    }
    if pending:
        tickets.add(pending["ticket"])
    tickets.update(x["pending"]["ticket"] for x in state.get("batch",{}).get("legs",[]) if x.get("pending"))
    total, grouped = exposure(acct, tickets, at)
    if total > D(spec.max_account_risk_usd) or grouped > D(spec.group_budget_usd):
        if pending:
            state["cancel"] = "RISK_LIMIT"
        else:
            state["interrupted"] = True
            plan.state = "paused_entries"
        state["reason"] = "RISK_LIMIT"


def restrictive_control(*values):
    return next((v for v in ("stop_add", "pause_add") if v in values), None)


def inherit(db, plan, spec, origins):
    from .handoff import same_action
    from .schemas import PlanSpec

    for step in spec.steps:
        if not step.condition.scale or not (pid := spec.positions.get(step.trigger)):
            continue
        group = db.get(m.Position, pid).group_id
        for src, version in origins:
            prior = PlanSpec.model_validate(db.get(m.Revision, (src, version)).spec)
            for old in prior.steps:
                if not old.condition.scale:
                    continue
                row = db.get(m.ConditionState, (src, version, old.id))
                old_ref = db.get(m.ConditionState, (src, version, old.trigger))
                reference = (old_ref.evidence.get("position_id") if old_ref else None) or prior.positions.get(old.trigger)
                gate = db.get(m.PlanControl, src)
                pause = restrictive_control(gate.facts.get("add"), gate.facts.get("add_rules", {}).get(old.rule_id)) if gate else None
                if src != plan.id and reference == pid and pause and old.rule_id == step.rule_id:
                    from .workflow_actions import control as controls
                    from .workflow_actions import record, require_v2
                    require_v2(db)
                    target = controls(db, plan)
                    existing = target.facts.get("add_rules", {}).get(step.rule_id)
                    pause = restrictive_control(pause, existing)
                    if existing != pause:
                        record(db, plan, add_rules={**target.facts.get("add_rules", {}), step.rule_id:pause})
                if not row or row.evidence.get("group") != group:
                    continue
                original = row.evidence
                if original.get("command"):
                    fail("RECONCILIATION_REQUIRED", "尚有未核实加仓")
                if same_action(old) == same_action(step) and original.get("reference") == pid:
                    state = deepcopy(original)
                else:
                    state = {
                        k: original[k]
                        for k in ("group", "filled_day", "closed_day")
                        if k in original
                    }
                    if (
                        old.condition.scale.stop_at == step.condition.scale.stop_at
                        and original.get("stopped", {}).get("reason") == "STOP_PRICE"
                    ):
                        state["stopped"] = original["stopped"]
                    if original.get("reference") == pid and original.get("once_done"):
                        state["once_done"] = True
                db.add(
                    m.ConditionState(
                        plan_id=plan.id, version=plan.version, step_id=step.id, evidence=state
                    )
                )
                break
