"""Recompute an approved rolling entry from current evidence, never the draft price."""

from decimal import Decimal

from . import candle_stop, entry_signal, managed_exit
from .candle_capture import capture_period
from .domain import fail
from .entry_session import check_pending_window, require_pending
from .order_target import budget_entry, contract


def projection(db, acct, step, at, observed=False):
    source = step.condition.signal
    bars = managed_exit.candles_covering(db, source, step.intent.symbol, at, source.points[0].start)
    return entry_signal.rolling_target(db, source, bars, at, contract(acct, step.intent), observed)


def check_projection(spec, step, line):
    price = Decimal(line["price"])
    direction = 1 if step.intent.order_type == "buy_stop" else -1
    if (price - Decimal(step.intent.sl)) * direction <= 0:
        fail("PROTECTION_DISTANCE", "固定止损须在当前挂价的亏损方向")
    if Decimal(step.intent.tp or 0) and (Decimal(step.intent.tp) - price) * direction <= 0:
        fail("PROTECTION_DISTANCE", "固定止盈须在当前挂价的盈利方向")
    for guard in spec.steps[1:]:
        if (Decimal(guard.condition.threshold) - price) * direction <= 0:
            fail("PROTECTION_DISTANCE", "保本触发价须位于当前挂价的盈利方向")


def check_open_window(acct, spec, at):
    if getattr(spec, "touch", False):
        return
    until = spec.entry_deadline // 60000 * 60000
    return check_pending_window(
        acct.identity, {"action": "open", "pending_until": until}, at, code="TREND_WINDOW_SHORT"
    )


def target(db, acct, plan, spec, step, at, live=None):
    source = step.condition.signal
    policy = source.trend_pending_v1
    if (
        plan.state != "active"
        or plan.version != plan.approved_version
        or acct.id != plan.account_id
    ):
        fail("NOT_APPROVED", "请核对当前账户与计划版本")
    until = None if spec.touch else spec.entry_deadline // 60000 * 60000
    if until and at >= until:
        fail("ENTRY_DEADLINE", "已达到券商挂单截止时间")
    if policy.invalidation or policy.missed != "wait":
        from .entry_preparation import prepared

        prep = prepared(db, plan)
        if not prep or not prep.value.get("started_at"):
            fail("NOT_APPROVED", "缺少值守起点")
        if prep.value.get("rolling_terminal"):
            fail(prep.value["rolling_terminal"], "改价前已错过本次机会")
        watch_invalidation(db, prep, step, at)
        status = prep.value.get("invalidation") or {}
        if status.get("terminal"):
            fail(status["terminal"], "入场已失效或缺少连续观察，请核对")
        if status.get("waiting"):
            fail(status["waiting"], "等待失效条件核实")
    from .entry_quality import require_grant

    require_grant(db, acct, step, at, plan.id)
    from .pending_capabilities import require_admission, require_current

    require_admission(acct, step, executing=True, gtc=spec.touch)
    require_current(acct, step.intent.order_type, at, gtc=spec.touch)
    require_pending(db, acct, step, at, gtc=spec.touch)
    comparison = entry_signal.verify_source(db, acct, step, at)
    from .entry_preparation import prepared
    grant = prepared(db, plan) if spec.touch else None
    if spec.touch:
        started = grant.value.get("started_at") if grant and isinstance(grant.value, dict) else None
        if type(started) is not int or not 0 < started <= at:
            fail("NOT_APPROVED", "缺少有效值守起点，请核对原计划")
    from .execution_inputs import HISTORY_MISSING, ApprovedHistory
    try:
        history = ApprovedHistory.read(grant.value if grant else {})
    except ValueError:
        fail("ANALYSIS_INPUT_PENDING", "审批历史缺口记录无效，请核对原计划")
    if (not history.bound and grant and grant.value.get("watch_v1")
            and entry_signal.watch_history(db, acct, step.intent.symbol, source)):
        fail("ANALYSIS_INPUT_PENDING", HISTORY_MISSING)
    line = projection(db, acct, step, at, history.bound)
    if issue := history.issue(line.get("history_gaps")):
        fail("ANALYSIS_INPUT_PENDING", issue)
    if grant and grant.value.get("watch_v1"):
        check_projection(spec, step, line)
    start, end = capture_period(at, source.timeframe, source.calendar)
    deadline = min(at + 30000, end, until or end)
    payload = step.intent.model_dump(mode="json", exclude_unset=True)
    payload.update(price=line["price"], **({"gtc": True} if spec.touch else {"pending_until": until}))
    from ..capabilities.context import CapabilityError

    passed = False
    try:
        entry_signal.check_pending_side(
            payload, acct.snapshot["quotes"].get(step.intent.symbol), at
        )
    except CapabilityError as error:
        if error.code == "ENTRY_LEVEL_PASSED" and policy.missed == "end":
            fail("TREND_MISSED", "已越过目标，本次入场结束")
        if live or error.code != "ENTRY_LEVEL_PASSED" or policy.missed != "chase":
            raise
        passed = True
    evidence = dict(trend=line, comparison=comparison, period_start=start, period_end=end)
    if step.initial_stop_v1:
        stop = candle_stop.resolve_entry(db, acct, plan, step, at)
        payload.update(sl=stop["sl"], entry_policy="fixed_v1")
        evidence["initial_stop"] = stop
        deadline = min(
            deadline,
            capture_period(at, step.initial_stop_v1.timeframe, step.stop_source.calendar)[1],
        )
    if policy.missed == "chase":
        from .trend_chase import observe

        if live:
            prep.value = {**prep.value, "rolling_path": {}}
        elif chase := observe(
            acct,
            prep,
            step,
            payload,
            Decimal(contract(acct, step.intent)["tick_size"]),
            at,
            start,
            passed,
        ):
            evidence["chase"] = chase
            deadline = min(deadline, chase["window"])
    # Bound the EA handoff too. An existing ticket may still be modified or cancelled.
    if live is None and payload.get("pending_until"):
        cutoff = check_open_window(acct, spec, at)
        if cutoff is not None:
            deadline = min(deadline, cutoff)
    budget = budget_entry(acct, spec, step, payload, at, replacing=live)
    payload["lots"] = budget["lots"]
    evidence.update(budget=budget, execution_deadline=deadline)
    return payload, evidence


def recheck(db, acct, plan, spec, cmd, at):
    payload, evidence = target(db, acct, plan, spec, spec.steps[0], at)
    if (
        cmd.version != plan.approved_version
        or not at < cmd.expires_at <= evidence["execution_deadline"]
        or any(
            payload.get(k) != cmd.payload.get(k) for k in ("symbol", "order_type", "pending_until")
        )
        or any(
            Decimal(payload.get(k) or 0) != Decimal(cmd.payload.get(k) or 0)
            for k in ("price", "sl", "tp", "lots", "max_deviation")
        )
    ):
        fail("CAPTURE_REQUOTE", "趋势线目标或风险额度已变化，等待重新计算")
    if evidence.get("chase"):
        cmd.rolling_guard = evidence["chase"]["guard"]


def estimate(db, acct, spec, step, at):
    """Review the projected target without freezing the illustration for dispatch."""
    from ..capabilities.context import CapabilityError
    from .entry_preparation import WAITABLE

    intent = step.intent
    result = dict(
        step_id=step.id,
        module="entry",
        state="estimate",
        estimated_at=at,
        order_type=intent.order_type,
        tp=intent.tp,
    )
    try:
        line = projection(db, acct, step, at, spec.touch and entry_signal.watch_history(db, acct, intent.symbol, step.condition.signal))
        from .watch_policy import enabled
        if spec.touch and enabled(acct):
            check_projection(spec, step, line)
        result.update(price=line["price"], trend=line)
        stop = intent.sl
        if step.initial_stop_v1:
            stop = candle_stop.display_stop(
                db,
                acct,
                intent.symbol,
                intent.order_type,
                contract(acct, intent),
                step.initial_stop_v1,
                step.stop_source,
                at,
            )["sl"]
        result["stop"] = stop
        terms = dict(intent.model_dump(exclude_none=True), price=line["price"], sl=stop)
        result.update(budget_entry(acct, spec, step, terms, at))
    except CapabilityError as error:
        if error.code not in WAITABLE | {"ANALYSIS_INPUT_PENDING", "SOURCE_NOT_READY"}:
            raise
        result["estimate_unavailable"] = error.code
    return result


def refresh_unsent(db, acct, plan, spec, step, prior, at):
    """Only a locally expired, never dispatched command may be superseded."""
    from ..capabilities.context import CapabilityError
    from .capture_management import _enqueue
    from .entry_preparation import WAITABLE
    from .pending_entry import _state

    if (
        prior.plan_id != plan.id
        or prior.account_id != acct.id
        or prior.version != plan.approved_version
    ):
        fail("TICKET_CONFLICT", "入场命令与账户或批准版本不一致")
    try:
        payload, evidence = target(db, acct, plan, spec, step, at)
        new = _enqueue(
            db,
            acct,
            plan,
            spec,
            step,
            payload,
            "roll-unsent:" + prior.id,
            expires_at=evidence["execution_deadline"],
            calculation=dict(evidence, supersedes=prior.id),
        )
    except CapabilityError as error:
        if error.code in {"TREND_INVALIDATED", "TREND_MISSED", "TREND_WINDOW_SHORT"}:
            consume(db, acct, plan, step, error.code)
            return "stop"
        if error.code in WAITABLE | {
            "TREND_COVERAGE_UNKNOWN",
            "ANALYSIS_INPUT_PENDING",
            "SOURCE_NOT_READY",
            "ENTRY_LEVEL_PASSED",
            "PROTECTION_DISTANCE",
            "GROUP_RISK_LIMIT",
            "SHARE_UNEXECUTABLE",
            "LOT_STEP",
        }:
            _state(db, plan, step, dict(status="waiting", reason=error.code))
            return "wait"
        plan.state = "stopped"
        _state(db, plan, step, dict(status="needs_review", reason=error.code))
        return "stop"
    prior.result = {"reason": "SUPERSEDED_BEFORE_DISPATCH"}
    _state(db, plan, step, dict(status="entry_sent", entry_command_id=new.id, reason=None))
    return "wait"


def invalidated(db, step, started, comparison, at):
    """Use the approved chart, never a broker spread, for invalidation."""
    source = step.condition.signal
    rule = source.trend_pending_v1.invalidation
    if not rule:
        return False

    def reached(value):
        price = Decimal(str(value))
        return (
            price >= Decimal(rule.price)
            if rule.direction == "above"
            else price <= Decimal(rule.price)
        )

    if rule.confirmation == "touch":
        if comparison["observed_at"] < started:
            fail("ANALYSIS_INPUT_PENDING", "等待启动后的首个有效样本")
        return reached(comparison["source_bid"])
    bound = source.model_copy(update={"timeframe": rule.timeframe})
    bars = managed_exit.candles_covering(db, bound, step.intent.symbol, at, started)
    observed = {
        (b["start"], b["end"]): b for b in bars if managed_exit.confirmed_observation(b, at)
    }
    for period in managed_exit.scheduled_bars(db, bound, started, at):
        if period[1] <= started:
            continue
        if period not in observed:
            fail("ANALYSIS_INPUT_PENDING", "等待失效周期收盘确认")
        entry_signal.require_close_tail(db, bound, {"bar": observed[period]})
        if reached(observed[period]["close"]):
            return True
    return False


def consume(db, acct, plan, step, reason):
    from .pending_entry import _state
    from .service import event

    plan.state = "expired"
    _state(
        db,
        plan,
        step,
        dict(status="completed", consumed=True, filled=False, cancelling=False, reason=reason),
    )
    event(
        db,
        acct,
        "plan_expired",
        dict(reason=reason),
        plan_id=plan.id,
        key=f"rolling-end:{plan.id}:{plan.approved_version}",
    )


def proven_touch(bars, rule, start, end):
    above = rule.direction == "above"
    for bar in bars:
        if (
            start <= bar["start"] < bar["end"] <= end
            and bar.get("complete")
            and managed_exit.confirmed_observation(bar, end)
        ):
            value = Decimal(str(bar["high" if above else "low"]))
            if value >= Decimal(rule.price) if above else value <= Decimal(rule.price):
                return True
    return False


def recover_touch(db, source, rule, start, end):
    from ..composite_series import read_window

    left = (start + 59999) // 60000 * 60000
    right = end // 60000 * 60000
    # Never treat a partial boundary minute as proof. Missing data cannot clear a gap.
    from ..live_window import lower_bound

    left = max(left, (lower_bound(end) + 59999) // 60000 * 60000)
    while left < right:
        stop = min(right, left + 86400000)
        page = read_window(
            db, source.composite_id, "M1", left, stop, revision_id=source.revision_id, now=end
        )
        if proven_touch(page["bars"], rule, left, stop):
            return True
        left = stop
    return False


def watch_invalidation(db, prep, step, at):
    """Observe during command waits and disconnections independently of broker permission."""
    from ..capabilities.context import CapabilityError
    from ..composite_quotes import sampled_observation
    from ..storage import CompositeRevision
    from .domain import FRESH_MS
    from .inputs import observation

    source = step.condition.signal
    policy = source.trend_pending_v1
    if not policy.invalidation or not prep.value.get("started_at"):
        return
    prior = prep.value.get("invalidation") or {}
    if prior.get("terminal"):
        if prior.get("gap_start") is not None and at >= prior.get("retry_at", 0):
            try:
                rev = db.get(CompositeRevision, source.revision_id)
                if (
                    rev
                    and rev.mapping_id == source.mapping_id
                    and rev.history_version_id == source.history_version_id
                    and recover_touch(
                        db, source, policy.invalidation, prior["gap_start"], prior["observed_at"]
                    )
                ):
                    prep.value = {
                        **prep.value,
                        "invalidation": dict(
                            terminal="TREND_INVALIDATED",
                            checked_at=at,
                            observed_at=prior["observed_at"],
                        ),
                    }
                    return
            except (ValueError, CapabilityError):
                pass
            prep.value = {**prep.value, "invalidation": dict(prior, retry_at=at + 60000)}
        return
    started = prep.value["started_at"]
    try:
        sample = {}
        if policy.invalidation.confirmation == "touch":
            revision = db.get(CompositeRevision, source.revision_id)
            if (
                not revision
                or revision.mapping_id != source.mapping_id
                or revision.history_version_id != source.history_version_id
            ):
                fail("SOURCE_BINDING_CHANGED", "失效行情版本发生变化")
            live, _ = observation(db, revision, at)
            obs = sampled_observation(live)
            if (
                not obs
                or not live.get("confirmed_tail_ready")
                or not 0 <= at - obs["observed_at"] <= FRESH_MS
            ):
                fail("ANALYSIS_INPUT_PENDING", "等待失效报价")
            sample = dict(
                observed_at=obs["observed_at"],
                source_bid=str(obs["value"]),
                epoch=live.get("connection_epoch"),
                revision=live.get("live_revision"),
            )
        hit = invalidated(db, step, started, sample, at)
        state = dict(sample, checked_at=at)
        if hit:
            state["terminal"] = "TREND_INVALIDATED"
        elif sample:
            last = prior.get("observed_at", started)
            if (
                sample["observed_at"] < last
                or sample["observed_at"] - last > FRESH_MS
                or sample["revision"] is None
                or sample["epoch"] is None
                or (
                    "revision" in prior
                    and (
                        prior["epoch"] != sample["epoch"]
                        or sample["revision"] - prior["revision"] not in (0, 1)
                    )
                )
            ):
                state.update(terminal="TREND_COVERAGE_UNKNOWN", gap_start=last, retry_at=at + 5000)
                try:
                    if recover_touch(db, source, policy.invalidation, last, sample["observed_at"]):
                        state.pop("gap_start")
                        state["terminal"] = "TREND_INVALIDATED"
                except (ValueError, CapabilityError):
                    pass  # Keep the gap terminal even if history cannot be read.
    except CapabilityError as error:
        state = dict(prior, waiting=error.code)
    prep.value = {**prep.value, "invalidation": state}
