"""Durable single-cross observation. No broker or upstream requests in this module."""

import logging
from decimal import Decimal, InvalidOperation

from ..capabilities.context import CapabilityError
from ..storage import CompositePreparation
from .domain import fail
from .entry_quality import atr_evidence, evaluate, quality_error, require_grant
from .pending_entry import _state

REVIEW = {
    "RECONSTRUCTION_LIMIT",
    "SOURCE_BINDING_CHANGED",
    "DRAWING_BINDING_CHANGED",
    "QUALITY_DISABLED",
    "QUALITY_UNVERIFIED",
    "CALENDAR_UNKNOWN",
    "CALENDAR_CONFLICT",
    "INVALID_MINUTES",
    "INVALID_OHLC",
    "REVISION_MISMATCH",
}
DELAYS = (5, 15, 30, 60)
MESSAGES = {
    "RECONSTRUCTION_LIMIT": "待核验区间过长，请检查历史覆盖或重选锚点",
    "ANALYSIS_INPUT_PENDING": "等待自建行情确认",
    "UNCONFIRMED": "收盘行情尚未确认",
    "INVALID_OHLC": "行情价格异常，请核对",
    "REVISION_MISMATCH": "行情版本不一致，请重新核验",
    "QUALITY_DISABLED": "行情策略已停用，请重新审阅",
    "QUALITY_UNVERIFIED": "保存后需重新核验行情",
    "SOURCE_BINDING_CHANGED": "行情或信号依据已变化，请重新审阅",
    "DRAWING_BINDING_CHANGED": "锚点价格已变化，请重新选择",
    "TAIL_MISSING": "收盘前分钟缺失",
    "OPEN_MISSING": "开盘分钟缺失",
    "CALENDAR_UNKNOWN": "交易日历缺少审核依据",
    "CALENDAR_CONFLICT": "交易日历与行情冲突",
    "ATR_COVERAGE": "ATR14 所需行情不完整",
    "EXTREME_UNVERIFIED": "锚点极值暂时无法确认",
    "MISSING_PERIOD": "缺少应交易的整根 K 线",
    "GAP_LIMIT": "分钟缺口超过允许范围",
    "EVIDENCE_MISSING": "分钟覆盖暂时无法核对",
    "COVERAGE_REQUIRED": "需要完整行情",
    "ENTRY_WINDOW_MISSED": "首次穿越已超过执行窗口，未下单",
    "MISSED_VERIFICATION": "错过核验窗口，未下单",
}


def describe(state):
    reason = state.get("quality_reason")
    if not reason:
        return None
    manual = bool(state.get("quality_review"))
    return dict(
        reason=reason,
        message=MESSAGES.get(reason, "行情依据暂不可用"),
        requires_review=manual,
        bar_start=state.get("quality_bar") or state.get("pending_bar"),
        attempts=state.get("attempts"),
        checked_at=state.get("checked_at"),
        next_check=state.get("next_check"),
        repair=state.get("repair"),
    )


def inspect_close(db, step, left, end, at, account_id=None):
    from .entry_signal import confirmed

    source = step.condition.signal
    prior, bar, baseline, level, proof = evaluate(
        db,
        source,
        step.intent.symbol,
        at,
        source.quality.policy,
        latest=False,
        cutoff=end,
        account_id=account_id,
    )
    if bar["start"] != left or bar["end"] != end or (source.points and baseline is None):
        quality_error("MISSING_PERIOD", left)
    cross = {"previous": str(prior["close"]), "prior_level": str(baseline)} if prior else {}
    hit = confirmed(bar["close"], level, source.direction, **cross)
    return hit, dict(
        start=left,
        observed_at=end,
        threshold=str(level),
        close=str(bar["close"]),
        direction=source.direction,
        basis=proof["basis_hash"],
        ordinal=proof["ordinal"],
        interval=proof["interval_hash"],
        sparse=proof["sparse"],
        checked_revision=proof["input_revision"],
        **cross,
    )


def with_atr(db, source, candidate, at):
    from .inputs import candle_capture_bar

    sample = candle_capture_bar(db, source, candidate["start"], at=at)
    try:
        atr = Decimal(str(sample.get("atr")))
    except InvalidOperation:
        quality_error("ATR_COVERAGE", candidate["start"])
    if (
        candidate["checked_revision"] != sample["input_revision"]
        or sample["bar"]["start"] != candidate["start"]
        or sample["bar"]["end"] != candidate["observed_at"]
        or sample["bar"]["close"] != candidate["close"]
        or not atr.is_finite()
        or atr <= 0
    ):
        quality_error("ATR_COVERAGE", candidate["start"])
    stamp = atr_evidence(db, source, sample, at)
    return dict(
        atr14=str(sample["atr"]),
        atr_proof=stamp,
        history_revision=sample["history_revision"],
        revision_id=source.revision_id,
        atr_run=sample["run_id"],
        input_revision=sample["input_revision"],
    )


def changed_before(db, source, version, current, end):
    from sqlalchemy import select

    from ..storage import CompositeMinuteInput as Minute

    if version == current:
        return False
    if version is None or current is None or current < version:
        return True
    return (
        db.scalar(
            select(Minute.start)
            .where(
                Minute.revision_id == source.revision_id,
                Minute.input_revision > version,
                Minute.input_revision <= current,
                Minute.start < end,
            )
            .limit(1)
        )
        is not None
    )


def verify_frozen(db, step, signal, at):
    if not signal["observed_at"] <= at < signal["execution_deadline"]:
        fail("ENTRY_WINDOW_MISSED", "收盘信号已过期")
    hit, check = inspect_close(db, step, signal["start"], signal["observed_at"], at)
    if changed_before(
        db,
        step.condition.signal,
        signal["checked_revision"],
        check["checked_revision"],
        signal["observed_at"],
    ):
        fail("SOURCE_BINDING_CHANGED", "已冻结信号之前的输入发生修订")
    if not hit or any(signal.get(k) != v for k, v in check.items() if k != "checked_revision"):
        fail("SOURCE_BINDING_CHANGED", "穿越依据已变化")
    current = with_atr(db, step.condition.signal, check, at)
    if any(signal.get(k) != current[k] for k in ("atr_proof", "atr14", "revision_id")):
        fail("SOURCE_BINDING_CHANGED", "信号 ATR 或历史版本已变化")


def wait_state(previous, reason, left, end, deadline, at, revision):
    same = previous.get("pending_bar") == left
    attempts = (previous.get("attempts", 0) if same else 0) + 1
    missed = at >= deadline
    manual = missed or reason in REVIEW
    delay = DELAYS[min(attempts - 1, len(DELAYS) - 1)]
    return dict(
        pending_bar=left,
        pending_end=end,
        first_wait_at=previous.get("first_wait_at", at) if same else at,
        attempts=attempts,
        checked_at=at,
        quality_reason="MISSED_VERIFICATION" if missed else reason,
        quality_review=manual,
        input_waiting=reason,
        waiting_revision=revision,
        next_check=None if manual else min(deadline, at + delay * 1000),
    )


def advance_trend(db, step, checkpoint, left, end, at, account_id=None):
    """Reuse the verified ordinal only for a non-trigger. Hits always take the full path."""
    from ..chart_alert_domain import Line, LinePoint, line_value
    from .candle_quality import BOUNDED, assess, read_quality, source_context
    from .domain import digest
    from .entry_quality import watch_rows
    from .entry_signal import confirmed

    source = step.condition.signal
    stamp = source.quality
    if not checkpoint or not source.points or checkpoint["basis"] != stamp.basis_hash:
        return None
    context = source_context(db, source, at)
    if stamp.calendar_hash != digest([source.calendar, context[1], context[3]]):
        fail("SOURCE_BINDING_CHANGED", "交易日历已变化")
    if changed_before(
        db, source, checkpoint["checked_revision"], context[2], checkpoint["observed_at"]
    ):
        fail("SOURCE_BINDING_CHANGED", "先前确认柱已修订")
    rows = watch_rows(db, source, step.intent.symbol, at, end, account_id, context, tail=True)
    if len(rows) != 2:
        quality_error("MISSING_PERIOD", left)
    prior, bar = rows
    if (bar["start"], bar["end"]) != (left, end) or prior["end"] != checkpoint["observed_at"]:
        quality_error("MISSING_PERIOD", left)
    if Decimal(prior["close"]) != Decimal(checkpoint["close"]):
        fail("SOURCE_BINDING_CHANGED", "前收盘已修订")
    facts = read_quality(db, source, rows, at, context=context, reconstruct=stamp.policy == BOUNDED)
    for item in facts.values():
        result = assess(item, "close", stamp.policy)
        if not result.allowed:
            quality_error(result.reason, item.start, item.gaps)
    points = [
        LinePoint(time=p.start, index=i, price=Decimal(p.price))
        for p, i in zip(source.points, (0, stamp.anchor_distance))
    ]
    index = checkpoint["ordinal"] + 1
    level = line_value(Line(kind="trend_line", points=points, extend_right=True), index)
    if confirmed(
        bar["close"],
        level,
        source.direction,
        previous=prior["close"],
        prior_level=checkpoint["threshold"],
    ):
        return None
    return dict(
        ordinal=index,
        basis=stamp.basis_hash,
        checked_revision=context[2],
        observed_at=end,
        close=str(bar["close"]),
        threshold=str(level),
    )


def observe_entry(db, acct, plan, spec, step, started, at, evidence):
    from .candle_capture import capture_period
    from .entry_signal import periods
    from .market_decisions import record
    from .quality_repair import enqueue

    source = step.condition.signal
    if evidence.get("frozen_trigger"):
        return evidence["frozen_trigger"]
    if at < (evidence.get("next_check") or 0):
        return
    prep = db.get(CompositePreparation, source.revision_id)
    revision = prep.input_revision if prep else None
    if evidence.get("candidate") and at >= min(
        spec.entry_deadline, evidence["pending_end"] + source.window_minutes * 60000
    ):
        return {
            **evidence["candidate"],
            "execution_deadline": min(
                spec.entry_deadline, evidence["pending_end"] + source.window_minutes * 60000
            ),
        }
    if (
        evidence.get("quality_review")
        and evidence.get("pending_end")
        and at >= min(spec.entry_deadline, evidence["pending_end"] + source.window_minutes * 60000)
        and evidence.get("quality_reason") != "MISSED_VERIFICATION"
    ):
        _state(db, plan, step, dict(quality_reason="MISSED_VERIFICATION", checked_at=at))
    if evidence.get("quality_review") and (
        evidence.get("input_waiting") in REVIEW
        or not changed_before(
            db,
            source,
            evidence.get("waiting_revision"),
            revision,
            evidence.get("pending_end") or at,
        )
    ):
        return
    cursor = evidence.get("cursor", started)
    checkpoint = evidence.get("quality_checkpoint")
    evaluated = evidence.get("evaluated_revision")
    candidate = evidence.get("candidate")
    left, end = evidence.get("pending_bar"), evidence.get("pending_end")
    deadline = spec.entry_deadline
    signal = None
    try:
        require_grant(db, acct, step, at, plan.id)
        for start, close in periods(db, source, cursor, at):
            if left is not None and (start, close) != (left, end):
                fail("SOURCE_BINDING_CHANGED", "待核验收盘时段已变化")
            left, end = start, close
            deadline = min(spec.entry_deadline, end + source.window_minutes * 60000)
            if not started < end < spec.entry_deadline:
                fail("SOURCE_BINDING_CHANGED", "信号超出批准区间")
            current = (
                advance_trend(db, step, checkpoint, left, end, at, getattr(acct, "id", None))
                if checkpoint and not candidate
                else None
            )
            if current is None:
                hit, current = inspect_close(db, step, left, end, at, getattr(acct, "id", None))
            else:
                hit = False
            if evaluated is not None and changed_before(
                db, source, evaluated, current["checked_revision"], cursor
            ):
                fail("SOURCE_BINDING_CHANGED", "此前已评估的行情发生修订，请核对首次穿越")
            evaluated = current["checked_revision"]
            if candidate and (
                not hit
                or any(candidate.get(k) != v for k, v in current.items() if k != "checked_revision")
            ):
                fail("SOURCE_BINDING_CHANGED", "等待期间首次穿越依据已变化")
            if hit:
                candidate = current
                signal = {**candidate, "execution_deadline": deadline}
                if at < deadline:
                    signal.update(with_atr(db, source, candidate, at))
                record(db, acct, plan, step, source, at, end, deadline,
                       "hit" if at < deadline else "missed", signal)
                cursor = end
                break
            record(db, acct, plan, step, source, at, end, deadline, "no_cross", current)
            checkpoint = current if source.points else None
            cursor = end
            left = end = None
        if left is not None and not signal:
            fail("SOURCE_BINDING_CHANGED", "原待核验周期不可用")
    except CapabilityError as error:
        reason = error.context.get("quality_reason", error.code)
        state = wait_state(evidence, reason, left, end, deadline, at, revision)
        repair = (
            enqueue(db, source, acct, plan, step, error.context, at, deadline, revision)
            if not state["quality_review"]
            else None
        )
        if repair in ("outside_window", "limited"):
            state.update(quality_review=True, next_check=None)
        notify = state["quality_review"] or at - state["first_wait_at"] >= 60000
        state["market_notice"] = bool(notify or evidence.get("market_notice"))
        if notify and not evidence.get("market_notice"):
            record(db, acct, plan, step, source, at, end, deadline, "blocked", state,
                   notice="market_rule_blocked")
        elif not evidence.get("quality_reason"):
            record(db, acct, plan, step, source, at, end, deadline, "waiting", state)
        if (
            evidence.get("quality_reason") != state["quality_reason"]
            or evidence.get("quality_review") != state["quality_review"]
        ):
            logging.getLogger(__name__).info("oms_quality %s", describe(state))
        _state(
            db,
            plan,
            step,
            {
                **state,
                "quality_checkpoint": checkpoint,
                "evaluated_revision": evaluated,
                "cursor": cursor,
                "candidate": candidate,
                "repair": repair,
                "quality_bar": error.context.get("bar_start"),
            },
        )
        return
    if evidence.get("market_notice") and cursor > evidence.get("cursor", started):
        record(db, acct, plan, step, source, at, evidence.get("pending_end"), deadline,
               "recovered", {"input_revision": evaluated}, notice="market_rule_recovered")
    _state(
        db,
        plan,
        step,
        dict(
            market_notice=False,
            cursor=cursor,
            quality_checkpoint=checkpoint,
            evaluated_revision=evaluated,
            pending_bar=None,
            pending_end=None,
            candidate=None,
            attempts=0,
            quality_review=False,
            quality_reason=None,
            input_waiting=None,
            repair=None,
            checked_at=at,
            frozen_trigger=signal,
            next_check=capture_period(at, source.timeframe, source.calendar)[1],
        ),
    )
    db.flush()
    return signal
