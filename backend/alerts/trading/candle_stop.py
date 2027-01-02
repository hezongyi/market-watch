"""Plan-only initial stops. Keep the price trigger and its ATR independent."""

from decimal import ROUND_CEILING
from decimal import Decimal as D
from types import SimpleNamespace

from ..capabilities.context import CapabilityError
from ..composite_series import period, read_window
from ..storage import CompositeRevision
from . import inputs, market_basis
from .domain import fail
from .order_target import contract, price
from .schemas import MarketBinding


def level(bar, side, tick, multiple, atr=None):
    high, low = D(str(bar["high"])), D(str(bar["low"]))
    if not 0 < low <= high or bar.get("session_conflict"):
        fail("ANALYSIS_INPUT_PENDING", "等待有效的参考 K 线")
    if D(multiple) and (not atr or D(atr) <= 0):
        fail("ANALYSIS_INPUT_PENDING", "等待已确认 ATR")
    buffer = D(multiple) * D(atr or 0)
    sell = side.startswith("sell")
    raw = high + buffer if sell else low - buffer
    result = price(raw, {"tick_size": tick}, up=sell)
    if D(result) <= 0:
        fail("PROTECTION_DISTANCE", "止损价格必须为正")
    return result


def binding(db, acct, symbol, policy, *, lock=False):
    from ..history_retention import lock_reference_values
    from .btc_feed import PREFIX
    from .service import check_terminal

    if policy.timeframe == "M1" and acct.identity["environment"] != "demo":
        fail("DEMO_POLICY", "M1 止损仅用于模拟账户")
    source = market_basis.sources(db, acct, {symbol}).get(symbol)
    if not source or source["composite_id"].startswith(PREFIX):
        fail("SOURCE_BINDING_CHANGED", "该品种尚无支持 K 线止损的自建行情")
    rev = db.get(CompositeRevision, source["revision_id"])
    if not rev:
        fail("SOURCE_BINDING_CHANGED", "行情版本不存在")
    check_terminal(db, acct, rev, symbol)
    if lock:
        lock_reference_values(db, {"composite_revision_id": rev.id})
    return MarketBinding.model_validate(
        {**source, "mapping_id": rev.mapping_id, "history_version_id": rev.history_version_id}
    )


def bind(db, acct, body):
    for data in body["steps"]:
        from .schemas import Step

        step = Step.model_validate(data)
        policy = step.initial_stop_v1 or (
            step.condition.scale and step.condition.scale.initial_stop_v1
        )
        if not policy:
            continue
        source = binding(db, acct, step.intent.symbol, policy, lock=True)
        for other in (
            step.stop_source,
            step.condition.signal,
            step.condition.capture,
            step.condition.market,
        ):
            if other and any(
                getattr(other, key) != getattr(source, key)
                for key in ("calendar", "composite_id", "revision_id")
            ):
                fail("SOURCE_BINDING_CHANGED", "止损与触发行情不一致，请重新预览")
        if step.initial_stop_v1:
            data["stop_source"] = source.model_dump(exclude_none=True)


def forming(db, source, start, end, at, signal_at, sample, *, illustration=False):
    """Read the whole observed bucket. At a different timeframe's close, cut at t exactly."""
    if signal_at and signal_at > start:
        # Don't include the first tick of the minute after the signal.
        page = read_window(
            db, source.composite_id, "M1", start, signal_at, revision_id=source.revision_id, now=at
        )
        bars = page["bars"]
        from .managed_exit import scheduled_bars

        minute = SimpleNamespace(**{**vars(source), "timeframe": "M1"})
        if (
            not bars
            or any(not b["complete"] or b["session_conflict"] for b in bars)
            or list(scheduled_bars(db, minute, start, signal_at))
            != [(b["start"], b["end"]) for b in bars]
        ):
            fail("ANALYSIS_INPUT_PENDING", "等待确认时刻之前的分钟行情")
        return dict(
            start=start,
            end=end,
            open=bars[0].get("open"),
            close=bars[-1].get("close"),
            high=str(max(D(x["high"]) for x in bars)),
            low=str(min(D(x["low"]) for x in bars)),
            observed_at=signal_at,
            input_revision=page["input_revision"],
        )
    page = read_window(
        db,
        source.composite_id,
        source.timeframe,
        start,
        end,
        revision_id=source.revision_id,
        provisional=True,
        now=at,
    )
    bar = next((b for b in page["bars"] if b["start"] == start and b["end"] == end), None)
    # Some MT4 feeds publish closed M1 and a fresh bid, without provisional M1.
    # This estimate must never supply an executable or frozen stop.
    if (illustration and bar and bar.get("source_confirmed") is True
            and not bar.get("session_conflict") and (bar.get("observed_minutes") or 0) > 0
            and start <= sample["observed_at"] <= at < end
            and start <= sample.get("source_time", sample["observed_at"]) <= at):
        bid = D(sample["value"])
        # Keep the preview candle and the illustrated stop on the same sample.
        return dict(start=start, end=end, open=bar.get("open"), close=str(bid),
                    high=str(max(D(bar["high"]), bid)),
                    low=str(min(D(bar["low"]), bid)), observed_at=sample["observed_at"],
                    input_revision=page["input_revision"])
    if not illustration and getattr(source, "mapping_id", None):
        from sqlalchemy import select

        from ..storage import Preference, RealtimeMapping
        target = db.get(RealtimeMapping, source.mapping_id)
        if target and db.scalar(select(Preference.key).where(Preference.key == "display_capacity:" + target.target_dataset_id)):
            fail("ANALYSIS_INPUT_PENDING", "实时分钟观测容量已满，等待恢复当前柱覆盖，禁止新增风险")
    if not bar or not bar["display_coverage_complete"] or bar["session_conflict"]:
        fail("ANALYSIS_INPUT_PENDING", "等待当前 K 线从开盘至今的完整观测")
    observations = [o for seg in bar["segments"] for o in seg["provisional_minutes"]]
    if (
        not observations
        or max(o["observed_at"] for o in observations) != sample["observed_at"]
        or (sample.get("epoch") is not None and observations[-1]["epoch"] != sample["epoch"])
        or not start <= sample["observed_at"] < end
        or not D(bar["low"]) <= D(sample["value"]) <= D(bar["high"])
        or any(
            o["observed_at"] > at or o["epoch"] != observations[-1]["epoch"] for o in observations
        )
    ):
        fail("ANALYSIS_INPUT_PENDING", "等待同一连接的最新 K 线极值")
    if sample.get("source_time") is not None:
        from sqlalchemy import select

        from ..storage import ObservedMinute, RealtimeMapping

        minute = observations[-1]["minute"]
        if (
            not minute["start"] <= sample["source_time"] < minute["end"]
            or D(minute["close"]) != D(sample["value"])
            or sample["source_time"] > at
        ):
            fail("ANALYSIS_INPUT_PENDING", "等待报价与分钟行情同步")
        dataset = db.get(RealtimeMapping, source.mapping_id).target_dataset_id
        if (
            db.scalar(
                select(ObservedMinute.start)
                .where(
                    ObservedMinute.dataset_id == dataset,
                    ObservedMinute.start.in_([o["minute"]["start"] for o in observations]),
                    ObservedMinute.epoch != sample["epoch"],
                )
                .limit(1)
            )
            is not None
        ):
            fail("ANALYSIS_INPUT_PENDING", "等待重连所在分钟确认")
    if signal_at == start:
        if not observations or observations[0]["minute"]["start"] != start:
            fail("ANALYSIS_INPUT_PENDING", "无法核实新柱首个观测")
        # Only the opening print is knowable on the first tick of the next bar.
        if not bar.get("open"):
            fail("ANALYSIS_INPUT_PENDING", "等待开盘首价")
        bar = dict.fromkeys(("open", "high", "low", "close"), bar["open"])
    return dict(
        start=start,
        end=end,
        open=bar.get("open"),
        close=bar.get("close"),
        high=bar["high"],
        low=bar["low"],
        observed_at=sample["observed_at"],
        input_revision=page["input_revision"],
        epoch=observations[-1]["epoch"],
    )


def resolve(db, acct, symbol, side, rule, policy, bound, at, *, signal_at=None, preview=False, illustration=False):
    from ..composite_quotes import sampled_observation
    from .protection import reference

    if not bound or binding(db, acct, symbol, policy) != bound:
        fail("SOURCE_BINDING_CHANGED", "止损行情绑定已改变")
    source = SimpleNamespace(**bound.model_dump(), timeframe=policy.timeframe)
    start, end = period(
        signal_at if signal_at is not None else at, policy.timeframe, source.calendar
    )
    if signal_at is not None and signal_at > at:
        fail("ANALYSIS_INPUT_PENDING", "确认时刻尚未到达")
    sample = None
    if not preview or not policy.shift:
        live, terminal = inputs.observation(db, db.get(CompositeRevision, source.revision_id), at)
        sample = sampled_observation(live)
        quote = live.get("quote") or {}
        if terminal and sample and quote.get("received_at"):
            if quote.get("connection_epoch") != live.get("connection_epoch"):
                fail("ANALYSIS_INPUT_PENDING", "等待当前连接的报价")
            sample = {
                **sample,
                "observed_at": quote["received_at"],
                "epoch": quote.get("connection_epoch"),
                "source_time": quote["source_time"],
            }
        if (
            not sample
            or not live.get("confirmed_tail_ready")
            or not 0 <= at - sample["observed_at"] <= 15000
            or not terminal
            and (
                live.get("market_session") != "scheduled_open" or not live.get("calendar_verified")
            )
        ):
            fail("ANALYSIS_INPUT_PENDING", "等待自建行情恢复")
    key = (
        acct.id,
        source.revision_id,
        policy.timeframe,
        start,
        policy.shift,
        policy.atr_period,
        policy.atr_multiple,
        symbol,
        signal_at,
        sample and sample["observed_at"],
        sample and sample.get("epoch"),
        preview,
        illustration,
    )
    cache = db.info.setdefault("initial_stop_samples", {})
    hit = cache.get(key)
    if hit and 0 <= at - hit[0] < 1000:
        evidence = hit[1]
    else:
        evidence = dict(
            revision_id=source.revision_id,
            timeframe=policy.timeframe,
            shift=policy.shift,
            calendar=source.calendar,
            as_of=signal_at or at,
        )
        if policy.shift or D(policy.atr_multiple):
            closed = inputs.confirmed_page(
                db, db.get(CompositeRevision, source.revision_id), source, start, at
            )
            bars = [b for b in closed["bars"] if b["end"] <= start]
            if len(bars) < max(1, policy.shift):
                fail("ANALYSIS_INPUT_PENDING", "等待已确认参考柱")
            if illustration and policy.timeframe in {"H1", "H4", "D1"}:
                from .managed_exit import review_reference
                bar, latest = review_reference(db, source, bars, max(0, policy.shift - 1), start)
            else:
                bar, latest = reference(db, source, bars, max(0, policy.shift - 1), start)
            if D(policy.atr_multiple):
                atr = inputs.candle_capture_bar(
                    db, source, latest["start"], at=at, atr_period=policy.atr_period
                )
                if (
                    atr["bar"]["end"] != latest["end"]
                    or atr["bar"]["high"] != latest["high"]
                    or atr["bar"]["low"] != latest["low"]
                ):
                    fail("ANALYSIS_INPUT_PENDING", "ATR 与参考行情不一致")
                evidence.update(atr=str(atr["atr"]), atr_end=latest["end"], run_id=atr["run_id"])
            if policy.shift:
                evidence.update(
                    start=bar["start"],
                    end=bar["end"],
                    high=str(bar["high"]),
                    low=str(bar["low"]),
                    input_revision=closed["input_revision"],
                    observed_at=bar["end"],
                )
        if not policy.shift:
            try:
                evidence.update(forming(db, source, start, end, at, signal_at, sample, illustration=illustration))
            except ValueError as exc:
                fail("ANALYSIS_INPUT_PENDING", str(exc))
        if len(cache) > 128:
            cache.clear()
        cache[key] = (at, evidence)
    return {
        **evidence,
        "sl": level(evidence, side, rule["tick_size"], policy.atr_multiple, evidence.get("atr")),
    }


def for_step(db, acct, step, at, *, signal_at=None, preview=False):
    if step.capture_fixed_sl:
        return {"sl": step.capture_fixed_sl}
    policy = step.initial_stop_v1 or step.condition.scale.initial_stop_v1
    bound = step.stop_source or step.condition.market
    return resolve(
        db,
        acct,
        step.intent.symbol,
        step.intent.order_type,
        contract(acct, step.intent),
        policy,
        bound,
        at,
        signal_at=signal_at,
        preview=preview,
    )


def check_distance(policy, payload, rule):
    sign = 1 if payload["order_type"].startswith("buy") else -1
    slip = D(payload.get("max_deviation", 0)) if payload["order_type"] in {"buy", "sell"} else D(0)
    gap = sign * (D(payload["price"]) - D(payload["sl"])) - slip
    minimum = max(
        D(policy.minimum_distance or 0) if policy else D(0), D(rule["stop_distance"]), D(rule["freeze_distance"])
    )
    take = D(payload.get("tp") or 0)
    if take and sign * (take - D(payload["price"])) - slip <= 0:
        fail("PROTECTION_DISTANCE", "最差允许成交价格已触及止盈")
    if gap <= 0 or gap < minimum:
        fail("PROTECTION_DISTANCE", "止损方向或距离不满足要求，等待新价格")


def display_stop(db, acct, symbol, side, rule, policy, bound, at):
    """Illustration only. No caller in approval, opening boundaries or dispatch."""
    from ..composite_chart import chart_page
    from ..live_window import lower_bound
    from ..observed_indicators import ObservedState
    from .broker_sessions import status

    try:
        return resolve(db, acct, symbol, side, rule, policy, bound, at, preview=True, illustration=True)
    except CapabilityError as error:
        if (
            error.code != "ANALYSIS_INPUT_PENDING"
            or (status(acct, symbol, at) or {}).get("phase") != "closed"
        ):
            raise
    rev = db.get(CompositeRevision, bound.revision_id)
    before = period(at, policy.timeframe, bound.calendar)[0]
    try:
        page = chart_page(
            db,
            bound.composite_id,
            policy.timeframe,
            before=before,
            count=max(20, policy.atr_period * 3 + 2),
            revision_id=bound.revision_id,
            now=at,
            retained=rev.seam < lower_bound(at),
        )
    except ValueError:
        fail("ANALYSIS_INPUT_PENDING", "等待历史参考柱")
    rows = page["bars"]
    if len(rows) < max(1, policy.shift) or any(
        b["end"] > before or not b.get("source_confirmed") or b.get("session_conflict")
        for b in rows[-max(1, policy.shift) :]
    ):
        fail("ANALYSIS_INPUT_PENDING", "等待上一交易时段数据")
    bar = rows[-max(1, policy.shift)]
    atr = None
    if D(policy.atr_multiple):
        observed = ObservedState({"name": "ATR", "params": {"period": policy.atr_period}})
        data = rows if policy.shift else rows[:-1]
        values = None
        for row in data:
            values = observed.step(row)
        if not values or not observed.initialized(values):
            fail("ANALYSIS_INPUT_PENDING", "历史 ATR 样本不足")
        atr = str(values["value"])
    return dict(
        historical=True,
        pending=True,
        revision_id=bound.revision_id,
        as_of=rows[-1]["end"],
        start=bar["start"],
        end=bar["end"],
        high=bar["high"],
        low=bar["low"],
        atr=atr,
        sl=level(bar, side, rule["tick_size"], policy.atr_multiple, atr),
        message="历史试算，开市后重新核验",
    )


def preview_stop(db, acct, q):
    from ..storage import now_ms

    source = binding(db, acct, q.symbol, q.initial_stop_v1 or q.rolling)
    rule = next((r for r in acct.snapshot.get("instruments", []) if r["symbol"] == q.symbol), None)
    if not rule or source.revision_id != q.revision_id:
        return {"pending": True, "message": "请刷新合约和自建行情"}
    try:
        at = now_ms()
        evidence = (display_stop(db, acct, q.symbol, q.side, rule, q.initial_stop_v1, source, at)
                    if q.initial_stop_v1 else {"sl": q.fixed_sl})
        if q.rolling:
            from . import entry_signal, managed_exit
            if any(getattr(q.rolling, k) != getattr(source, k) for k in ("revision_id", "composite_id", "calendar")):
                fail("SOURCE_BINDING_CHANGED", "趋势线与当前账户行情不匹配")
            bound = q.rolling.model_copy(update=source.model_dump())
            managed_exit.check_trend_grid(bound.points, D(rule["tick_size"]))
            bars = managed_exit.candles_covering(db, bound, q.symbol, at, bound.points[0].start)
            line = entry_signal.rolling_target(db, bound, bars, at, rule,
                entry_signal.watch_history(db, acct, q.symbol, bound))
            evidence.update(trend=line, estimated_at=at)
            q = q.model_copy(update={"sizing": q.sizing.model_copy(update={"price": line["price"]})})
        return preview_budget(acct, q, evidence, at)
    except CapabilityError as error:
        return {"pending": True, "message": error.message}


def preview_budget(acct, q, evidence, at):
    """Illustration only. Resolve contract, valuation and fees on the server."""
    from .order_target import budget_entry
    from .schemas import Action

    params = q.sizing
    if not params:
        return evidence
    if q.symbol not in {"EURUSD", "XAUUSD", "USDCAD", "BTCUSD"}:
        return dict(evidence, budget_error="该合约暂不支持风险试算")
    if any(D(v) <= 0 for v in (params.price, params.lots, params.max_loss_usd,
                               params.max_account_risk_usd, params.max_deviation)):
        return dict(evidence, budget_error="请补齐手数和风险限制")
    rolling = getattr(q, "rolling", None)
    kind = "_limit" if rolling and (rolling.direction == "above") != (q.side == "buy") else "_stop"
    intent = Action(action="open", symbol=q.symbol, rule_version=params.rule_version,
                    order_type=q.side if params.market else q.side + kind,
                    price=params.price, sl=evidence["sl"], lots=params.lots, tp=params.tp,
                    max_loss_usd=params.max_loss_usd, max_deviation=params.max_deviation,
                    max_spread=params.max_deviation,
                    sizing="risk_budget_usd_v1" if params.dynamic else "fixed_lots_v1")
    step = SimpleNamespace(id="entry", module="entry", intent=intent, condition=SimpleNamespace(signal=rolling),
                           initial_stop_v1=None if params.legacy_capture_sample else q.initial_stop_v1)
    spec = SimpleNamespace(steps=[step], opening_policy=None, group_budget_usd=params.group_budget_usd,
                           touch=bool(params.parts), entry_policy=SimpleNamespace(parts=params.parts),
                           max_account_risk_usd=params.max_account_risk_usd)
    try:
        rule = contract(acct, intent)
        if D(params.price) % D(rule["tick_size"]):
            fail("PRICE_STEP", "入场价未对齐合约价格步长")
        budget = budget_entry(acct, spec, step, intent.model_dump(exclude_none=True), at)
        if params.exits:
            from .exits import check_exit_sizes
            steps = [
                SimpleNamespace(portions=x.portions, targets=[], intent=SimpleNamespace(
                    action="close", position_step="entry", original_fraction=x.original_fraction,
                    lots=x.lots, small_share_policy="skip_entry"))
                for x in params.exits
            ]
            lots = D(budget["lots"])
            try:
                check_exit_sizes(SimpleNamespace(steps=steps), "entry", lots, rule)
            except CapabilityError as exc:
                count = max(x.portions or 0 for x in params.exits)
                tick = D(rule["lot_step"])
                required = (D(rule["lot_min"]) / tick).to_integral_value(rounding=ROUND_CEILING) * tick
                message = exc.message
                if count and lots < required * count:
                    message = (f"预计 {lots.normalize():f} 手，分 {count} 份至少需要 "
                               f"{(required * count).normalize():f} 手")
                return dict(evidence, budget_error=message, budget_reason=exc.code)
        return dict(evidence, budget=budget)
    except CapabilityError as error:
        return dict(evidence, budget_error=error.message, budget_reason=error.code)


def estimate(db, acct, spec, step, at):
    from .order_target import budget_entry

    try:
        evidence = display_stop(
            db,
            acct,
            step.intent.symbol,
            step.intent.order_type,
            contract(acct, step.intent),
            step.initial_stop_v1,
            step.stop_source,
            at,
        )
        payload = {**step.intent.model_dump(exclude_none=True), "sl": evidence["sl"]}
        return dict(
            stop=evidence["sl"],
            stop_evidence=evidence,
            **budget_entry(acct, spec, step, payload, at),
        )
    except CapabilityError as exc:
        if exc.code in {"SOURCE_BINDING_CHANGED", "DEMO_POLICY"}:
            raise
        return dict(estimate_unavailable=exc.code)


def resolve_entry(db, acct, plan, step, at, signal=None):
    from . import models as m
    from .pending_entry import _state

    row = db.get(m.ConditionState, (plan.id, plan.approved_version, step.id))
    state = row.evidence if row else {}
    close = step.intent.order_type in {"buy", "sell"}
    if close and state.get("frozen_stop"):
        if binding(db, acct, step.intent.symbol, step.initial_stop_v1) != step.stop_source:
            fail("SOURCE_BINDING_CHANGED", "已确认止损的行情绑定已变化")
        return state["frozen_stop"]
    signal_at = signal["observed_at"] if close else None
    evidence = for_step(db, acct, step, at, signal_at=signal_at)
    prior = state.get("stop_evidence")
    if prior and (
        prior["start"] > evidence["start"]
        or (
            prior["start"] == evidence["start"]
            and (D(prior["high"]) > D(evidence["high"]) or D(prior["low"]) < D(evidence["low"]))
        )
    ):
        fail("SOURCE_BINDING_CHANGED", "参考 K 线极值回退，请核对行情")
    if not close:
        from .market_basis import reference_quote

        reference = reference_quote(
            db, acct, step.intent.symbol, step.stop_source.model_dump(exclude_none=True), at
        )
        quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
        if not quote or abs(D(reference["bid"]) - D(quote["bid"])) > D(step.intent.max_deviation):
            fail("ANALYSIS_INPUT_PENDING", "等待自建与券商报价一致")
    if close:
        _state(db, plan, step, {"frozen_stop": evidence})
    elif not prior or any(
        prior.get(k) != evidence.get(k) for k in ("sl", "start", "high", "low", "atr")
    ):
        _state(db, plan, step, {"stop_evidence": evidence})
    return evidence


def recheck(db, acct, plan, spec, cmd, at):
    from . import models as m
    from .entry_session import require_pending
    from .entry_signal import check_pending_side, verify_source
    from .order_target import budget_entry
    from .service import event

    step = spec.steps[0]
    if not step.initial_stop_v1 or cmd.payload["action"] != "open" or cmd.generation is not None:
        return
    row = db.get(m.ConditionState, (plan.id, cmd.version, step.id))
    facts = row.evidence if row else {}
    if cmd.step_id != step.id and cmd.id != facts.get("entry_command_id"):
        return
    payload = cmd.payload.copy()
    if step.condition.capture:
        if payload["order_type"] in {"buy", "sell"}:
            return
        evidence = for_step(db, acct, step, at)
        if D(evidence["sl"]) != D(payload["sl"]):
            fail("CAPTURE_REQUOTE", "捕捉止损改变，请重新核对")
    else:
        if payload["order_type"] not in {"buy", "sell"}:
            require_pending(db, acct, step, at)
            check_pending_side(payload, acct.snapshot["quotes"].get(step.intent.symbol), at)
        if cmd.step_id != step.id:
            from .candle_pending import verify_gap

            verify_gap(acct, payload, facts.get("stop_cursor"), at)
            if spec.opening_policy:
                from .entry_preparation import prepared

                prep = prepared(db, plan)
                if (
                    not prep
                    or at >= spec.opening_policy["deadline"]
                    or prep.value.get("retest_cancel")
                ):
                    fail("PLAN_EXPIRED", "开市授权已截止")
                if (
                    prep.value.get("opening_dispatch", {}).get("branch") == "retest"
                    and at >= prep.value["opening"]["window"]
                ):
                    fail("PLAN_EXPIRED", "回踩挂单窗口已截止")
        if step.condition.signal and cmd.step_id != step.id:
            from .entry_quality import require_grant

            require_grant(db, acct, step, at, plan.id)
            verify_source(db, acct, step, at)
        evidence = resolve_entry(db, acct, plan, step, at, facts.get("frozen_trigger"))
        payload["sl"] = evidence["sl"]
    budget = budget_entry(acct, spec, step, payload, at)
    if step.condition.capture and D(payload["lots"]) != D(budget["lots"]):
        fail("CAPTURE_REQUOTE", "捕捉手数改变，请重新核对")
    payload["lots"] = budget["lots"]
    cmd.stop_calculation = {"initial_stop": evidence, "budget": budget}
    if payload != cmd.payload:
        from .commands import stop_record
        cmd.payload = payload
        event(
            db,
            acct,
            "initial_stop_repriced",
            dict(stop=evidence, budget=budget, **stop_record(cmd.stop_calculation, payload, step.intent.max_loss_usd)),
            plan_id=plan.id,
            command_id=cmd.id,
        )
