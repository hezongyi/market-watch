"""Scale approvals use stable limits. Quote-dependent scenarios never authorize a trade."""

from decimal import Decimal as D

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from ..storage import now_ms
from . import models as m
from .domain import FRESH_MS, fail
from .group_risk import exposure
from .handoff import live, verified_order
from .money import usd_rate, usd_tick_value
from .order_target import contract
from .scale_math import allocation, boundary, fmt, levels, simulate
from .schemas import CandleCapture


def source(step, timeframe):
    if not step.condition.market:
        fail("SOURCE_BINDING_CHANGED", "加仓需要获批自建行情")
    return CandleCapture(
        **step.condition.market.model_dump(), timeframe=timeframe, max_chase_atr="0.3"
    )


def first_opportunity_fill(db, cmd, run):
    batch = (run.evidence.get("scale") or {}).get("batch")
    if not batch:
        return True
    return db.scalar(select(m.Position.id).join(
        m.RuleRun, m.RuleRun.command_id == m.Position.origin_key
    ).where(
        m.Position.account_id == cmd.account_id, m.Position.group_id == run.target_id,
        m.RuleRun.account_id == cmd.account_id, m.RuleRun.plan_id == cmd.plan_id,
        m.RuleRun.version == cmd.version, m.RuleRun.rule_id == run.rule_id,
        m.RuleRun.evidence["scale"]["batch"].as_string() == batch,
    ).limit(1)) is None


def parts(spec, policy):
    if not spec.touch and policy.parts is None:
        return None
    if policy.repeat or policy.once and (policy.once.confirmation != "intrabar" or policy.once.catch_up):
        fail("INVALID_SCALE", "分票加仓只允许日线或盘中触价挂单，不支持追入")
    return policy.parts or 3


def progress(db, acct, group, anchor, d):
    """Reconstruct from actual opening facts, including closed and handed-off tickets."""
    last = D(anchor["open_price"])
    if not group:
        return dict(count=0, used=D(0), index=0, once_used=False, last=last)
    positions = list(
        db.execute(
            select(m.Position, m.RuleRun)
            .join(m.RuleRun, m.RuleRun.command_id == m.Position.origin_key)
            .where(
                m.Position.account_id == acct.id,
                m.Position.group_id == group.id,
                m.RuleRun.account_id == acct.id,
                m.RuleRun.position_id != m.Position.id,
                m.RuleRun.target_id == group.id,
            )
        )
    )
    seen = set()
    index = 0
    once_used = False
    used = D(0)
    for pos, run in positions:
        used += D(pos.anchor["lots"])
        if d * (D(pos.anchor["open_price"]) - last) > 0:
            last = D(pos.anchor["open_price"])
        origin = run.evidence.get("scale", {})
        key = (run.plan_id, run.version, run.rule_id, origin.get("batch") or pos.id)
        if key in seen:
            continue
        seen.add(key)
        if origin.get("mode") == "once":
            once_used |= run.position_id == anchor.get("position_id")
        elif origin:
            index += 1
    if len(seen) != group.adds:
        fail("RECONCILIATION_REQUIRED", "加仓次数和成交记录不一致")
    return dict(count=len(seen), used=used, index=index, once_used=once_used, last=last)


def review(db, acct, spec, step, at, *, anchor=None):
    part_count = parts(spec, step.condition.scale)
    if part_count:
        from .touch import enabled
        if not enabled(acct):
            fail("TOUCH_UNAVAILABLE", "当前账户尚未开放触价加仓")
    intent = step.intent
    policy = step.condition.scale
    d = 1 if intent.order_type == "buy" else -1
    rule = contract(acct, intent)
    if at >= spec.add_deadline:
        fail("ADD_EXPIRED", "加仓期限已过")
    if not step.condition.market:
        fail("SOURCE_BINDING_CHANGED", "缺少加仓行情")
    if acct.identity["environment"] != "demo" and (
        policy.repeat == "M1" or policy.once and policy.once.timeframe == "M1"
    ):
        fail("DEMO_POLICY", "分钟加仓仅供模拟验收")
    for pending in (
        [intent.order_type + ("_limit" if policy.daily == "limit" else "_stop")]
        if policy.daily
        else []
    ) + (
        [intent.order_type + "_stop"]
        if policy.once and policy.once.confirmation == "intrabar"
        else []
    ):
        if part_count:
            from .pending_capabilities import missing
            if missing(acct.snapshot,pending):
                fail("PENDING_EXPIRY_UNVERIFIED", "加仓需要终端、桥接均能核实票据身份、成交与原生到期")
        flag = "pending_expiry_v1" if pending == "sell_stop" else "split_pending_expiry_v1"
        if not acct.snapshot.get(flag) or not acct.snapshot.get("pending_expiry_receipt_v1"):
            fail("PENDING_EXPIRY_UNVERIFIED", "终端未证实支持原生到期和回执")
    group = None
    if anchor is not None:
        if (anchor["symbol"], anchor["order_type"]) != (intent.symbol, intent.order_type):
            fail("INCOMPATIBLE_POSITION", "加仓品种和方向须与原仓一致")
        if policy.once and policy.once.unit == "r" and anchor.get("risk_basis") == "unknown":
            fail("ORIGINAL_R_UNKNOWN", "缺少首仓风险依据，请改用价格距离")
        if pid := spec.positions.get(step.trigger):
            pos = db.get(m.Position, pid)
            if not pos or pos.account_id != acct.id:
                fail("MANAGEMENT_CONFLICT", "加仓参考仓不属于当前账户")
            group = db.get(m.TradingGroup, pos.group_id)
            anchor = {**anchor, "position_id": pid}
            members = set(
                db.scalars(
                    select(m.Position.id).where(
                        m.Position.account_id == acct.id,
                        m.Position.group_id == group.id,
                        m.Position.status != "closed",
                    )
                )
            )
            if members - set(spec.positions.values()):
                fail("SHARED_DEPENDENCY", "请一起审阅交易组持仓")
    else:
        first = spec.steps[0].intent
        anchor = {"open_price": first.price or "0", "lots": first.lots}
    stats = progress(db, acct, group, anchor, d)
    sizes = allocation(policy, rule, D(anchor["lots"]), spec.max_adds, d, **stats)
    if part_count:
        from .ticket_terms import capacity, minimum
        from .touch import allocate
        floor=minimum(acct,intent.symbol)
        sizes["minimum_fee"]=str(floor)
        for key in ("once","next_lots"):
            if not D(sizes.get(key) or 0):
                continue
            amounts=allocate(sizes[key],part_count,rule)
            capacity(db,acct,len(amounts),managed=len(spec.positions))
            if floor and floor*len(amounts)*usd_rate(acct,at)>=min(D(intent.max_loss_usd),D(spec.group_budget_usd),D(spec.max_account_risk_usd)):
                fail("RISK_LIMIT","加仓逐票最低费用已达风险上限")
            sizes[key+"_allocation"]=amounts
    if not stats["last"]:
        # No hypothetical entry price for a future dynamic capture.
        sizes.update(spaces=None, paths=[], reachable=None)
    if not sizes["available_count"] or not D(sizes["available_lots"]):
        fail("ADD_LIMIT", "已达到加仓上限")
    if not D(sizes["once"]) and not sizes["next_lots"]:
        fail("ADD_LIMIT", "无可用档位或比例量低于最小手数")
    if sizes["reachable"] == "0":
        fail("ADD_LIMIT", "停止价或累计手数不足以再加一档")
    return dict(
        step_id=step.id,
        rule_id=step.rule_id,
        module="add",
        alias=step.trigger,
        state="waiting",
        group_id=group.id if group else None,
        adds=stats["count"],
        used_lots=fmt(stats["used"]),
        next_index=stats["index"] + 1,
        scale=sizes,
        previous_budget=group.budget if group else {},
        budget=dict(
            max_adds=spec.max_adds,
            group_budget_usd=spec.group_budget_usd,
            total_lots=policy.total_lots,
        ),
        requires_break_even=step.requires_break_even,
    )


def sample(db, step, timeframe, at):
    from .inputs import candle_capture_sample

    return candle_capture_sample(db, source(step, timeframe), at=at)


def estimate(db, acct, q):
    from .market_basis import sources
    from .schemas import MarketBinding

    at = now_ms()
    step = q.step.model_copy(deep=True)
    intent = step.intent
    policy = step.condition.scale
    if (
        not policy
        or not acct.snapshot.get("complete")
        or not 0 <= at - acct.observed_at <= FRESH_MS
    ):
        fail("NOT_READY", "等待已核实持仓与报价")
    d = 1 if intent.order_type == "buy" else -1
    rule = contract(acct, intent)
    quote = acct.snapshot["quotes"].get(intent.symbol)
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE", "等待执行报价")
    bid, ask = D(quote["bid"]), D(quote["ask"])
    group = None
    if q.ticket:
        ref = live(acct, q.ticket)
        if (ref["symbol"], ref["order_type"]) != (intent.symbol, intent.order_type):
            fail("INCOMPATIBLE_POSITION", "请确认加仓品种及方向")
        orders = [ref]
        pos = db.scalar(
            select(m.Position).where(
                m.Position.account_id == acct.id,
                m.Position.ticket == q.ticket,
                m.Position.status == "open",
            )
        )
        if pos:
            group = db.get(m.TradingGroup, pos.group_id)
            ref = {**pos.anchor, "position_id": pos.id}
            orders = [
                verified_order(db, acct, p)
                for p in db.scalars(
                    select(m.Position).where(
                        m.Position.account_id == acct.id,
                        m.Position.group_id == group.id,
                        m.Position.status == "open",
                    )
                )
            ]
    else:
        ref = dict(open_price=q.entry, lots=q.lots, sl=q.sl)
        orders = [ref]
    rate = usd_rate(acct, at)
    orders = [
        {**o, "fees_usd": fmt((D(o.get("commission", 0)) + D(o.get("swap", 0))) * rate)}
        for o in orders
    ]
    stats = progress(db, acct, group, ref, d)
    sizes = allocation(policy, rule, D(ref["lots"]), q.max_adds, d, **stats)
    value = usd_tick_value(acct, rule, at) / D(rule["tick_size"])
    total, grouped = exposure(acct, {o["ticket"] for o in orders if o.get("ticket")}, at)
    reserved = None
    filled_day = None
    if group:
        for row in db.scalars(
            select(m.ConditionState)
            .join(m.Plan, m.Plan.id == m.ConditionState.plan_id)
            .where(
                m.Plan.account_id == acct.id,
                m.Plan.approved_version == m.ConditionState.version,
                m.ConditionState.evidence["group"].as_string() == group.id,
            )
        ):
            if row.evidence.get("filled_day") is not None:
                filled_day = max(filled_day or 0, row.evidence["filled_day"])
            if row.evidence.get("command"):
                reserved = row.evidence
    pending = reserved.get("pending") if reserved else None
    reserved_loss = D(0)
    if reserved and not pending:
        # No verified ticket yet: the broker snapshot cannot establish which
        # part of this reservation is already included in aggregate exposure.
        fail("RECONCILIATION_REQUIRED", "加仓指令仍在核对，暂不估算剩余额度")
    for leg in ((reserved.get("batch") or {}).get("legs", [reserved]) if reserved else []):
        pending = leg.get("pending")
        if not pending:
            fail("RECONCILIATION_REQUIRED", "加仓分票待核实")
        actual = next(
            (
                o
                for o in acct.snapshot["orders"]
                if o["ticket"] == pending["ticket"] and o["status"] == "pending"
            ),
            None,
        )
        if not actual or any(
            D(actual[key]) != D(pending[field])
            for key, field in (("lots", "lots"), ("open_price", "price"), ("sl", "sl"))
        ):
            fail("RECONCILIATION_REQUIRED", "等待核实原预占")
        reserved_loss += exposure(acct, {actual["ticket"]}, at)[1]
    batch = (reserved or {}).get("batch", {})
    if batch:
        if any(
            D(leg["pending"][key]) != D(pending[key])
            for leg in batch["legs"] for key in ("price", "sl")
        ):
            fail("RECONCILIATION_REQUIRED", "分票改价中，等待核实各票预占")
        pending = {**pending, "lots": reserved["reservation"]["lots"]}
    budget = min(D(q.group_budget_usd), D(q.max_account_risk_usd) - total + grouped + reserved_loss)
    tick = D(rule["tick_size"])
    price = stats["last"]
    gap = D(sizes["gap"])
    stop = D(policy.stop_at or 0)
    scenario = q.mode or ("daily" if policy.daily else "repeat" if policy.repeat else "once")
    timeframe = {
        "daily": "D1",
        "repeat": policy.repeat,
        "once": policy.once.timeframe if policy.once else None,
    }[scenario]
    if not timeframe or scenario == "daily" and not policy.daily:
        fail("ADD_CONFIGURATION", "该方式未启用")
    target = None
    result = dict(
        as_of=quote["observed_at"],
        allocation=sizes,
        account_risk=fmt(total),
        reservation=reserved.get("reservation") if reserved else None,
        pending_risk=fmt(reserved_loss),
        pending=pending,
        available_risk=fmt(budget - grouped - reserved_loss
                           - D((reserved or {}).get("reservation", {}).get("unsent_risk", 0))),
        bid=fmt(bid),
        ask=fmt(ask),
        group_risk=fmt(grouped),
        mode=scenario,
        timeframe=timeframe,
        assumed=not q.ticket,
        used_lots=fmt(stats["used"]),
        count=stats["count"],
    )
    try:
        if not step.condition.market:
            binding = sources(db, acct, {intent.symbol}).get(intent.symbol)
            if not binding:
                fail("SOURCE_BINDING_CHANGED", "缺少自建行情")
            from ..storage import CompositeRevision

            rev = db.get(CompositeRevision, binding["revision_id"])
            step.condition.market = MarketBinding(
                **{
                    **binding,
                    "history_version_id": rev.history_version_id if rev else binding["revision_id"],
                    "mapping_id": rev.mapping_id if rev else None,
                }
            )
        if policy.daily and q.add_deadline is not None:
            from .scale_calendar import daily_windows

            if q.add_deadline > at + 10000 * 3600000:
                fail("ADD_CONFIGURATION", "请缩短试算期限")
            windows = daily_windows(db, source(step, "D1"), at, q.add_deadline, q.max_adds)
            result.update(daily_opens=windows, add_deadline=q.add_deadline)
            from .candle_capture import capture_period
            from .scale_calendar import periods

            left, right = capture_period(at, "D1", step.condition.market.calendar)
            today = bool(
                left < at < q.add_deadline
                and filled_day != left
                and (policy.repeat or policy.once)
                and next(periods(db, source(step, "D1"), left, right), None)
            )
            if not reserved:
                sizes = allocation(
                    policy, rule, D(ref["lots"]), q.max_adds, d,
                    days=len(windows), today=today, **stats
                )
                result["allocation"] = sizes
            result["today_available"] = today and not reserved
        data = sample(db, step, timeframe, at)
        bar = data["reference_bar"]
        if not bar.get("source_confirmed") or not bar.get("complete") or bar.get("session_conflict"):
            fail("ANALYSIS_INPUT_PENDING", "等待完整参考柱")
        result.update(atr=data["atr14"], bar_end=data["reference_end"])
        fixed = policy.fixed_sl
        if policy.initial_stop_v1:
            from .candle_stop import for_step
            root = for_step(db, acct, step, at, preview=True)
            result["stop_evidence"] = root
            fixed = root["sl"]
        target = levels(
            data["reference_bar"],
            data["atr14"],
            d,
            policy.daily if scenario == "daily" else "breakout",
            tick,
            D(policy.offset) if scenario == "daily" else D(".3"),
            D(policy.fraction),
            fixed,
        )
        result["reference"] = target
    except CapabilityError as exc:
        result["source_issue"] = exc.code
    if pending:
        after = dict(stats)
        after["last"] = D(pending["price"])
        after["count"] += int(not batch.get("triggered"))
        after["used"] += D(pending["lots"])
        if pending["mode"] == "once":
            after["once_used"] = True
        elif not batch.get("triggered"):
            after["index"] += 1
        result["allocation"] = allocation(
            policy, rule, D(ref["lots"]), q.max_adds, d,
            days=len(result["daily_opens"]) if "daily_opens" in result else None,
            **after,
        )
    if q.replay_days and policy.daily and step.condition.market:
        from .scale_replay import replay

        try:
            result["replay"] = replay(
                db,
                step,
                at,
                q.replay_days,
                tick,
                price,
                gap,
                D(sizes["available_lots"]),
                policy.ladder[stats["index"] :][: sizes["available_count"]],
            )
        except CapabilityError as error:
            result["replay"] = {"reason": error.code, "rows": []}
    distance = D(q.distance)
    if q.atr_multiple:
        if "atr" not in result:
            fail("ANALYSIS_INPUT_PENDING", "等待 ATR14")
        distance = D(q.atr_multiple) * D(result["atr"])
    if reserved and (not pending or pending["mode"] != scenario or batch.get("triggered")):
        result.update(simulate(orders, d, value, bid, ask, distance, [], budget))
        result["reason"] = "GROUP_RESERVED"
        return result
    if pending:
        target = pending
        result["reference"] = pending
    candidates = []
    amounts = [sizes["once"]] if scenario == "once" else policy.ladder[stats["index"] :]
    used = stats["used"]
    for n, lots in enumerate(amounts):
        if "daily_opens" in result:
            today = scenario != "daily" and result.get("today_available")
            if n >= len(result["daily_opens"]) + int(bool(pending or today)):
                result["reason"] = "NO_MORE_SESSIONS"
                break
        if not D(lots) or n >= sizes["available_count"] or used + D(lots) > D(policy.total_lots):
            result["reason"] = "ADD_LIMIT"
            break
        if n == 0 and pending and D(lots) != D(pending["lots"]):
            result["reason"] = "GROUP_RESERVED"
            break
        if n == 0 and target:
            entry, sl = D(target["price"]), D(target["sl"])
            risk_distance = abs(entry - sl)
        else:
            if not gap or not (target or q.stop_distance or policy.fixed_sl):
                result["reason"] = "ANALYSIS_INPUT_PENDING"
                break
            entry = price + d * gap
            sl = (
                D(policy.fixed_sl)
                if policy.fixed_sl
                else entry - d * (D(q.stop_distance) if q.stop_distance else risk_distance)
            )
        reason = boundary(d, entry, price, gap, stop)
        if reason:
            result["reason"] = reason
            break
        candidates.append(
            dict(
                price=fmt(entry),
                sl=fmt(sl),
                lots=lots,
                assumed=n > 0 or not target or scenario != "daily",
            )
        )
        price = entry
        used += D(lots)
        if abs(entry - sl) * value * D(lots) > D(intent.max_loss_usd):
            result["reason"] = "RISK_LIMIT"
            break
    result.update(simulate(orders, d, value, bid, ask, distance, candidates, budget))
    return result
