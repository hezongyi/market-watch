"""Bind one closure, one account and explicit execution alternatives to a revision."""

from decimal import Decimal as D
from functools import lru_cache

from ..calendar_profile import closures_from
from ..capabilities.context import CapabilityError
from ..domain import calendar_from, scheduled_open, session_bounds
from ..storage import Instrument, instant
from .candle_quality import verify_session_identity
from .domain import digest, fail
from .market_binding import selected
from .order_target import contract
from .schemas import OpeningChoice

MIN = 60_000
PIPS = {"EURUSD": "0.0001", "USDCAD": "0.0001", "XAUUSD": "0.01"}


def fmt(n):
    return format(n, "f")


@lru_cache(maxsize=64)
def interval(calendar, closures, minute):
    """Only infer a window bounded by reviewed calendar observations."""

    def opened(t):
        return scheduled_open(instant(t), calendar, closures=closures)

    if opened(minute):
        return None

    # Search exact minute boundaries, including short daily maintenance breaks.
    def edge(start, step, want):
        return next(
            (t for t in range(start + step, start + step * 11521, step) if opened(t) == want), None
        )

    last = edge(minute, -MIN, True)
    first = edge(minute, MIN, True)
    end = None
    if first:
        day_end = int(session_bounds(instant(first), calendar)[1].timestamp() * 1000)
        end = next((t for t in range(first + MIN, day_end, MIN) if not opened(t)), day_end)
    session = getattr(calendar, "session", None)
    if (
        not last
        or not end
        or not session
        or not (
            session.reviewed_start <= instant(last) and instant(end + MIN) <= session.reviewed_end
        )
    ):
        return None
    return last + MIN, first, end


def binding(db, acct, symbol):
    pair = selected(db, acct, symbol, ready=False)
    if not pair:
        return None
    rev, target = pair
    inst = db.get(Instrument, target.instrument_id)
    profile = inst.calendar_profile if inst else None
    from .market_binding import LEGACY

    if target.identity.get("calendar_version") == LEGACY and symbol in acct.snapshot.get(
        "broker_sessions", {}
    ).get("states", {}):
        return rev, None, (), digest([rev.id, LEGACY])
    if not profile:
        return None
    if profile.get("revision") != target.identity.get("calendar_version"):
        return None
    if "shadow" in profile["revision"].lower():
        return None
    verify_session_identity(profile, target.identity)
    calendar = calendar_from(rev.rules["aggregation_calendar"], profile, explicit=True)
    return rev, calendar, closures_from(profile), digest(profile)


def last_bar(db, rev, timeframe, close, at):
    from ..composite_chart import chart_page

    page = chart_page(
        db, rev.composite_id, timeframe, before=close, count=1, revision_id=rev.id, now=at
    )
    bar = next(iter(page["bars"]), None)
    if (
        not bar
        or not bar.get("source_confirmed")
        or not bar.get("complete")
        or (
            bar.get("session_conflict")
            or not close - (4 * 86400000 if timeframe == "M1" else 86400000) < bar["end"] <= close
        )
    ):
        fail("ANALYSIS_INPUT_PENDING", "等待上一时段已确认的自建收盘价")
    return page, bar


def reference_only(db, acct, symbol, at, rev=None):
    """Account-bound fallback for direction only. No session or trading claims."""
    if not rev:
        pair = selected(db, acct, symbol, ready=False)
        if not pair:
            return {"status": "unknown"}
        rev = pair[0]
    result = {"status": "unknown", "reason": "交易时段未核验，开市越价需核对"}
    try:
        _, bar = last_bar(db, rev, "M1", at, at)
        result["reference"] = dict(source="close", close=str(bar["close"]), at=bar["end"])
    except (ValueError, CapabilityError):
        pass
    return result


def context(db, acct, symbol, at, *, fixed=False):
    from .broker_sessions import conflicts, status
    from .session_exceptions import closure

    result = _context(db, acct, symbol, at, fixed=fixed)
    session = status(acct, symbol, at)
    if session:
        result["broker_session"] = session
        if result["status"] == "unknown" and session["phase"] == "closed":
            result["reason"] = "MT4 常规休市，恢复报价后核验原挂单，越价需核对"
        if result["status"] == "closed":
            result["source"]["session_revision"] = session["revision"]
    if (
        result["status"] == "closed"
        and not result.get("clock")
        and conflicts(
            db, acct, symbol, result["start"], min(result["end"], result["start"] + 300000), at
        )
    ):
        result["reason"] = "开市窗口与券商交易时段不一致，越价需核对"
    if db is not None and (end := closure(db, acct, symbol, at)):
        result.update(holiday_until=end)
        if not result.get("clock"):
            result["reason"] = "券商特殊休市，恢复报价后核验原挂单，越价需核对"
    return result


def _context(db, acct, symbol, at, *, fixed=False):
    from .workflow_actions import require_capability

    quote = acct.snapshot.get("quotes", {}).get(symbol)
    if quote and 0 <= at - quote["observed_at"] <= 15000 and D(quote["ask"]) >= D(quote["bid"]) > 0:
        return {"status": "quoted"}
    try:
        source = binding(db, acct, symbol)
        if not source:
            return reference_only(db, acct, symbol, at)
        rev, calendar, closures, version = source
        from .broker_sessions import native_window

        native = None if fixed else native_window(acct, symbol, at, db)
        bounds = native or (interval(calendar, closures, at // MIN * MIN) if calendar else None)
    except (CapabilityError, ValueError):
        return {"status": "unknown"}
    if not bounds:
        return reference_only(db, acct, symbol, at, rev)
    close, start, end = bounds
    snap = acct.snapshot
    quote = snap.get("quotes", {}).get(symbol)
    # A stale terminal row must not hide the last trusted two-sided observation.
    retained = snap.get("last_verified_quotes", {}).get(symbol)
    quote = max(
        (
            q
            for q in (quote, retained)
            if q and close - 15 * MIN <= q["observed_at"] < close and D(q["ask"]) >= D(q["bid"]) > 0
        ),
        key=lambda q: q["observed_at"],
        default=None,
    )
    ref = None
    if quote:
        ref = dict(source="mt4", bid=quote["bid"], ask=quote["ask"], at=quote["observed_at"])
    if not ref:
        try:
            _, bar = last_bar(db, rev, "M1", close, at)
            if bar["end"] >= close - 15 * MIN:
                ref = dict(source="close", close=str(bar["close"]), at=bar["end"])
        except (ValueError, CapabilityError):
            pass
    tape = snap.get("opening_tapes", {}).get(symbol)
    pending = bool(
        snap.get("pending_expiry_receipt_v1")
        and snap.get("split_pending_expiry_v1")
        and snap.get("pending_expiry_v1")
    )
    reason = None
    try:
        require_capability(db, minimum=7 if native and not start else 6 if native else 5)
    except CapabilityError:
        reason = "等待支持开市策略的值守进程"
    if (
        not snap.get("opening_agent_v2")
        or not tape
        or not pending
        or (native and tape.get("tradable") is None)
    ):
        reason = "当前终端未验证连续报价或原生挂单到期，越价需核对"
    if (
        native
        and tape
        and tape.get("tradable") is not None
        and any(
            t >= close and allowed
            for (t, _, _), allowed in zip(tape["ticks"], tape["tradable"], strict=True)
        )
    ):
        reason = "休市期间出现可交易报价，时段待核对"
    if not ref:
        ref = reference_only(db, acct, symbol, at, rev).get("reference")
    if native and (
        not snap.get("broker_online")
        or not snap.get("ea_online")
        or symbol in snap.get("broker_halts", {})
    ):
        reason = "等待本品种的交易状态恢复，越价需核对"
    if not native and not fixed:
        reason = "未核实本账户的实际交易时段，按原价挂单，越价需核对"
    if not ref or ref["source"] != "mt4":
        reason = "缺少上一时段券商双边报价，按原价挂单，越价需核对"
    return dict(
        status="closed",
        **(dict(clock="first_recovery_v1", retest_available=bool(end)) if native else {}),
        start=start,
        end=end,
        close=close,
        reference=ref,
        source=dict(
            calendar=rev.rules["aggregation_calendar"],
            revision_id=rev.id,
            composite_id=rev.composite_id,
            mapping_id=rev.mapping_id,
            history_version_id=rev.history_version_id,
            calendar_digest=version,
        ),
        reason=reason,
        market=bool(tape and tape["bounded_market"]),
        pip=PIPS.get(symbol),
    )


def freeze(choice, order, tick, unit):
    p, sl = D(order.price), D(order.sl) if order.sl else None
    d = 1 if order.order_type.startswith("buy") else -1
    stop = order.order_type.endswith("_stop")
    if (choice.strategy == "improve" and stop) or (
        choice.strategy in {"chase", "retest"} and not stop
    ):
        fail("OPENING_POLICY", "请核对挂单类型与开市策略")
    if (sl is not None and d * (p - sl) <= 0) or p % tick:
        fail("OPENING_POLICY", "请核对原始止损和入场价格步长")

    def distance(v):
        if v is None:
            return D(0)
        value = (unit * D(v) // tick) * tick
        if value <= 0:
            fail("OPENING_POLICY", "允许距离不足一个报价步长")
        return value

    a, b = distance(choice.distance), distance(choice.maximum)
    if b and b <= a:
        fail("OPENING_POLICY", "最大跳空必须大于追入距离")
    limit = p + d * a * (1 if stop else -1)
    boundary = p + d * b
    if min(boundary, limit) <= 0:
        fail("OPENING_POLICY", "价格边界超出合约范围")
    tp = D(order.tp or 0)
    worst = limit if stop else p
    if tp and d * (tp - worst) <= 0:
        fail("OPENING_POLICY", "允许追入边界须在固定止盈之前")
    if choice.min_rr and (not tp or (sl is not None and d * (tp - worst) < D(choice.min_rr) * abs(worst - sl))):
        fail("OPENING_POLICY", "需要固定止盈且满足最低收益风险比")
    return dict(
        choice=choice.model_dump(exclude_none=True),
        price=fmt(p),
        sl=fmt(sl) if sl is not None else None,
        tp=fmt(tp),
        order_type=order.order_type,
        direction=d,
        stop=stop,
        tick=fmt(tick),
        risk=fmt(abs(p - sl)) if sl is not None else None,
        a=fmt(a),
        b=fmt(b),
        limit=fmt(limit),
        retest=fmt(p + d * a) if b else None,
        boundary=fmt(boundary) if b else None,
    )


def build(db, acct, spec, choice, at, *, legacy_review=False):
    from ..storage import CompositeRevision
    from .entry_preparation import mode
    from .inputs import confirmed_atr

    if mode(spec) not in {"signal", "pending"} or spec.schema_version != 2 or spec.split_entry:
        fail("OPENING_POLICY", "仅支持独立单票价格挂单")
    step = spec.steps[0]
    order = step.intent
    if order.order_type not in {"buy_stop", "sell_stop", "buy_limit", "sell_limit"}:
        fail("OPENING_POLICY", "开市策略仅适用于挂单")
    ctx = context(db, acct, order.symbol, at, fixed=legacy_review)
    if ctx["status"] != "closed" or ctx["reason"]:
        fail("OPENING_POLICY", ctx.get("reason") or "休市时段已改变，请重新审阅")
    if choice.clock != ctx.get("clock"):
        fail("OPENING_POLICY", "开市计时方式已变化，请更新应用并重新审阅")
    if choice.maximum and not ctx["end"]:
        fail("OPENING_POLICY", "无法确认本次交易时段结束，不支持回踩委托")
    if choice.distance and not ctx["market"]:
        fail("OPENING_POLICY", "当前执行通道不支持限定市价偏离")
    if step.condition.signal and step.condition.signal.revision_id != ctx["source"]["revision_id"]:
        fail("SOURCE_BINDING_CHANGED", "自建参考版本不匹配")
    ref = ctx["reference"]
    q = D(ref["ask" if order.order_type.startswith("buy") else "bid"])
    if (D(order.price) - q) * (1 if order.order_type in {"buy_stop", "sell_limit"} else -1) <= 0:
        fail("OPENING_POLICY", "挂单方向与休市前报价不符，请核对")
    rule = contract(acct, order)
    unit = abs(D(order.price) - D(order.sl)) if order.sl else D(0)
    if step.initial_stop_v1:
        if not choice.clock or not step.stop_source or step.stop_source.revision_id!=ctx["source"]["revision_id"]:
            fail("OPENING_POLICY","动态止损需要相同自建行情与首次恢复时钟")
        if choice.unit=="R" and (choice.distance or choice.maximum):
            if not step.initial_stop_v1.shift:
                fail("OPENING_POLICY","休市时尚无当前 K 线，请使用 pip 或 ATR")
            from .candle_stop import for_step
            root=for_step(db,acct,step,at,preview=True)
            order=order.model_copy(update={"sl":root["sl"]})
            unit=abs(D(order.price)-D(order.sl))
    evidence = None
    if choice.unit == "pip":
        if not ctx["pip"]:
            fail("OPENING_POLICY", "合约 pip 未核实")
        unit = D(ctx["pip"])
    elif choice.unit == "ATR":
        rev = db.get(CompositeRevision, ctx["source"]["revision_id"])
        page, bar = last_bar(db, rev, choice.timeframe, ctx["close"], at)
        atr = confirmed_atr(db, page, bar, bar["end"], atr_period=choice.period)
        evidence = dict(run=atr["run_id"], bar=bar["start"], end=bar["end"], value=atr["atr"])
        unit = D(atr["atr"])
    result = freeze(choice, order, D(rule["tick_size"]), unit)
    if step.initial_stop_v1:
        result.update(dynamic_stop=True,sl=None)
        if order.sl:
            result["risk_reference"]={k:v for k,v in root.items() if k not in {"as_of","input_revision","run_id"}}
    deadline = spec.bounded(spec.entry_deadline or spec.expires_at)
    if choice.dispatch_until is not None:
        from .workflow_actions import require_capability

        require_capability(db, minimum=7)
        deadline = min(deadline, choice.dispatch_until)
    expiry = min(ctx["end"] or deadline, deadline)
    if deadline <= at or (not choice.clock and expiry <= ctx["start"]):
        fail("OPENING_POLICY", "入场期限须覆盖下次开市")
    return dict(
        **result,
        account=acct.id,
        identity=digest(acct.identity),
        symbol=order.symbol,
        version=order.rule_version,
        **(
            dict(
                clock=choice.clock,
                expected=ctx["start"],
                deadline=deadline,
                closure_id=digest([acct.id, acct.identity, order.symbol, ctx["close"]]),
                closed_at=ctx["close"],
                fee_per_lot=fmt(commission_rate(acct, order.symbol)),
            )
            if choice.clock
            else dict(start=ctx["start"], window=min(ctx["start"] + 300000, expiry), until=expiry)
        ),
        reference=ref,
        source=ctx["source"],
        unit=fmt(unit),
        atr=evidence,
    )


def verify(db, acct, spec, at):
    policy = spec.opening_policy
    if policy:
        check = build(
            db,
            acct,
            spec,
            OpeningChoice.model_validate(policy["choice"]),
            at,
            legacy_review=not policy.get("clock"),
        )
        if policy.get("clock"):
            # build has revalidated the current closure, reference and capabilities.
            # Keep the approved schedule provenance when only forecast hours move.
            if (
                check["expected"] != policy["expected"]
                and check["closure_id"] == policy["closure_id"]
            ):
                if "session_revision" in policy["source"] and "session_revision" in check["source"]:
                    check["source"] = {
                        **check["source"],
                        "session_revision": policy["source"]["session_revision"],
                    }
            check["expected"] = policy["expected"]
        if check != policy:
            fail("OPENING_POLICY", "开市参数或证据已变化，请重新审阅")


def estimates(acct, spec, at, *, db=None):
    from .order_target import budget_entry

    policy, step = spec.opening_policy, spec.steps[0]
    # Display-only sample. Never modify the signed opening policy or execution state.
    root = None
    reason = "DYNAMIC_STOP"
    if policy.get("dynamic_stop") and db is not None:
        from .candle_stop import display_stop
        try:
            root = display_stop(db, acct, step.intent.symbol, step.intent.order_type,
                                contract(acct, step.intent), step.initial_stop_v1, step.stop_source, at)
        except CapabilityError as exc:
            reason = exc.code
    rows = []
    for name, price in (
        ("original", policy["price"]),
        ("market", policy["limit"] if D(policy["a"]) else None),
        ("retest", policy["retest"]),
    ):
        if not price:
            continue
        # Price the worst allowed fill as a fixed price, without adding slippage twice.
        if name == "market" and not policy["stop"]:
            price = policy["price"]
        row = dict(branch=name, price=price)
        sl = policy["sl"]
        if policy.get("dynamic_stop"):
            if not root:
                rows.append({**row, "unavailable": reason})
                continue
            sl = root["sl"]
            row.update(sl=sl, historical=bool(root.get("historical")), reference_end=root.get("end"))
        try:
            # The market boundary already includes the worst permitted price.
            row.update(budget_entry(acct, spec, step, {"price": price, "sl": sl}, at))
            if D(policy["tp"]) and D(price) != D(sl):
                row["rr"] = fmt(abs(D(policy["tp"]) - D(price)) / abs(D(price) - D(sl)))
        except CapabilityError as error:
            row["unavailable"] = error.code
        rows.append(row)
    return rows


def commission_rate(acct, symbol):
    """Conservative observed round-trip charge per lot, in deposit currency."""
    return max(
        (
            abs(D(o["commission"])) / D(o["lots"])
            for o in acct.snapshot.get("history", [])
            if o.get("symbol") == symbol
            and o.get("status") == "closed"
            and o.get("commission")
            and D(o["commission"]) < 0
            and D(o["lots"]) > 0
        ),
        default=D(0),
    )


def fee_usd(acct, policy, lots, at, charged="0"):
    from .money import usd_rate

    native = max(D(policy.get("fee_per_lot", "0")) * D(lots), D(policy.get("minimum_fee", "0")), -D(charged or "0"))
    return native * usd_rate(acct, at) if native else D(0)
