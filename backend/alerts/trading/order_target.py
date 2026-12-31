"""Translate approved reference levels to broker-executable targets."""
from datetime import datetime, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from sqlalchemy import select

from . import models as m
from .domain import fail
from .money import usd_tick_value


def contract(acct, intent):
    for rule in acct.snapshot.get("instruments", []):
        if rule["symbol"] == intent.symbol and rule["version"] == intent.rule_version:
            return rule
    fail("INSTRUMENT_CHANGED", "Approved broker contract unavailable")


def price(value, rule, *, up):
    step = Decimal(rule["tick_size"])
    amount = Decimal(value)
    if amount % step == 0 and amount.as_tuple().exponent >= -10:
        return format(amount, "f")
    units = (amount / step).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)
    return format(units * step, "f")


def risk_size(acct, intent, entry, stop, at):
    rule = contract(acct, intent)
    loss = (abs(Decimal(entry) - Decimal(stop)) / Decimal(rule["tick_size"])
            * usd_tick_value(acct, rule, at))
    if loss <= 0:
        fail("RISK_LIMIT", "Protected entry distance must be positive")
    amount = min(Decimal(intent.lots), Decimal(intent.max_loss_usd) / loss)
    step = Decimal(rule["lot_step"])
    lots = (amount / step).to_integral_value(rounding=ROUND_FLOOR) * step
    if lots < Decimal(rule["lot_min"]):
        fail("SHARE_UNEXECUTABLE", "Risk budget is below the minimum lot")
    return format(lots, "f")


def short_target(acct, intent, sample, at):
    rule = contract(acct, intent)
    entry = price(sample["entry"], rule, up=False)
    stop = price(sample["initial_sl"], rule, up=True)
    return {**sample, "entry": entry, "initial_sl": stop,
            "lots": risk_size(acct, intent, entry, stop, at)}


def entry_command(db, plan_id, version, step_id):
    """Follow a confirmed cancel/replace without changing the logical step."""
    state = db.get(m.ConditionState, (plan_id, version, step_id))
    if state and state.evidence.get("entry_command_id"):
        return db.get(m.Command, state.evidence["entry_command_id"])
    return db.scalar(select(m.Command).where(m.Command.plan_id == plan_id,
                     m.Command.version == version, m.Command.step_id == step_id))


def rolling_entry(step):
    return bool(step.condition.signal and step.condition.signal.trend_pending_v1)


def managed_pending(step):
    return bool(step.initial_stop_v1 or rolling_entry(step))


def tracked_entry(first):
    signal = (first.get("condition") or {}).get("signal") or {}
    return bool(first.get("initial_stop_v1") or first.get("capture_fixed_sl") or signal.get("trend_pending_v1"))


def logical_entry(db, revision, cmd):
    steps = revision.spec.get("steps", [])
    if not steps:
        return False
    first = steps[0]
    if revision.spec.get("entry_policy") and cmd.payload.get("gtc"):
        return True
    if not tracked_entry(first):
        return first["id"] == cmd.step_id
    current = entry_command(db, cmd.plan_id, cmd.version, first["id"])
    return bool(current and current.id == cmd.id and current.account_id == cmd.account_id
                and current.plan_id == cmd.plan_id and current.version == cmd.version)


def entry_cost(db,acct,revision,cmd):
    if not revision:
        return None
    from .ticket_terms import minimum
    floor = minimum(acct,cmd.payload["symbol"])
    steps = revision.spec.get("steps", [])
    if floor or (getattr(cmd,"request_id",None) or "").startswith(("direct:", "direct-part:")) or any(
        ((s.get("condition") or {}).get("scale") or {}).get("parts") for s in steps
    ) or revision.spec.get("entry_policy"):
        from .opening_policy import commission_rate
        policy = revision.spec.get("opening_policy_v3") or revision.spec.get("opening_policy_v2") or {}
        rate = max(commission_rate(acct,cmd.payload["symbol"]),Decimal(policy.get("fee_per_lot") or 0))
        return {"minimum_fee":str(floor),"fee_per_lot":str(rate)}
    if not logical_entry(db,revision,cmd):
        from .opening_policy import commission_rate
        if any(((s.get("condition") or {}).get("scale") or {}).get("initial_stop_v1") for s in revision.spec.get("steps",[])):
            return {"fee_per_lot":str(commission_rate(acct,cmd.payload["symbol"]))}
        return None
    policy = revision.spec.get("opening_policy_v3") or revision.spec.get("opening_policy_v2")
    if policy:
        return policy
    first=revision.spec["steps"][0]
    if tracked_entry(first) or cmd.payload.get("gtc"):
        from .opening_policy import commission_rate
        return {"fee_per_lot":str(commission_rate(acct,cmd.payload["symbol"]))}
    return None


def broker_offset(snapshot):
    clock = snapshot.get("broker_clock")
    if not clock:
        return None
    offset = clock - snapshot["captured_at"] // 1000
    rounded = round(offset / 900) * 900
    if abs(rounded) <= 14 * 3600 and abs(offset - rounded) <= 15:
        return rounded
    return None


def fill_bar(snapshot, order, binding, state):
    from .candle_capture import capture_period as period

    offset = broker_offset(snapshot)
    if not state.get("submitted_at") or offset is None or state.get("broker_offset") != offset:
        return None
    utc = verified_fill_time(snapshot, order, since=state["submitted_at"])
    if utc is None:
        return None
    return period(utc, binding.timeframe, binding.calendar)[0]


def verified_fill_time(snapshot, order, *, since):
    offset = broker_offset(snapshot)
    if offset is None:
        return None
    try:
        opened = datetime.strptime(order.get("open_time") or order["broker_time"], "%Y.%m.%d %H:%M:%S")
    except ValueError:
        return None
    utc = int(opened.replace(tzinfo=timezone.utc).timestamp() - offset) * 1000
    return utc if since - 15000 <= utc <= snapshot["captured_at"] + 15000 else None


def budget_entry(acct, spec, step, payload, at, *, replacing=None):
    """Resolve the approved cap against the current portfolio and worst fill."""
    from .exits import check_exit_sizes
    from .group_risk import exposure, size
    from .initial import entry_exposure

    intent = step.intent
    rule = contract(acct, intent)
    tickets = replacing if isinstance(replacing, set) else {replacing["ticket"]} if replacing else set()
    total, replaced = exposure(acct, tickets, at)
    total -= replaced
    available = min(Decimal(intent.max_loss_usd), Decimal(spec.max_account_risk_usd) - total)
    if spec.group_budget_usd:
        available = min(available, Decimal(spec.group_budget_usd))
    unit, _ = entry_exposure(acct, intent, {**payload, "lots": "1"}, rule, at)
    fee = Decimal(0)
    cap = Decimal(intent.lots)
    dynamic = getattr(step,"initial_stop_v1",None)
    signal = getattr(getattr(step, "condition", None), "signal", None)
    rolling = getattr(signal, "trend_pending_v1", None)
    details = {}
    if rolling:
        from .candle_stop import check_distance
        check_distance(dynamic, {**intent.model_dump(exclude_none=True), **payload}, rule)
        if isinstance(replacing, dict) and intent.sizing == "risk_budget_usd_v1" and (
            Decimal(payload["price"]) == Decimal(replacing["open_price"])
            and Decimal(payload["sl"]) == Decimal(replacing["sl"])
        ):
            cap = min(cap, Decimal(replacing["lots"]))
    if dynamic and not rolling:
        from .candle_stop import check_distance
        terms={**intent.model_dump(exclude_none=True),**payload}
        check_distance(dynamic,terms,rule)
        if spec.opening_policy:
            from .opening_execution import fill_violation
            sign=spec.opening_policy["direction"]
            worst=Decimal(terms["price"])
            if terms["order_type"] in {"buy","sell"}:
                worst+=sign*Decimal(terms["max_deviation"])
            if fill_violation(spec.opening_policy,terms,worst):
                fail("PROTECTION_DISTANCE","动态止损不满足开市最低收益风险比")
    if (getattr(spec,"touch",False) or rolling or spec.opening_policy or dynamic or getattr(step,"capture_fixed_sl",None)) and step.module=="entry":
        from .opening_policy import commission_rate, fee_usd
        fee=fee_usd(acct,spec.opening_policy or {"fee_per_lot":commission_rate(acct,intent.symbol)},1,at)
        unit+=fee
        margin=Decimal(rule["margin_per_lot"])
        free=Decimal(acct.snapshot["free_margin"])
        if margin<=0 or free<margin*Decimal(rule["lot_min"]):
            fail("MARGIN_LIMIT","可用保证金不足")
        if intent.sizing=="risk_budget_usd_v1":
            cap=min(cap,free/margin)
        elif cap*margin>free:
            fail("MARGIN_LIMIT","固定手数超过可用保证金")
    lots = size(rule, available, unit, cap, intent.sizing == "risk_budget_usd_v1")
    charges = {}
    if getattr(spec,"touch",False):
        from .ticket_terms import minimum, size_with_fees
        if minimum(acct,intent.symbol):
            lots, charges = size_with_fees(acct,rule,spec.entry_policy.parts,lots,unit-fee,fee,available,at,
                                            dynamic=intent.sizing=="risk_budget_usd_v1")
    if rolling:
        limits = {"account": Decimal(spec.max_account_risk_usd) - total,
                  "entry": Decimal(intent.max_loss_usd)}
        if spec.group_budget_usd:
            limits["group"] = Decimal(spec.group_budget_usd)
        if intent.sizing == "risk_budget_usd_v1":
            limits.update(margin=free / margin * unit, contract=Decimal(rule["lot_max"]) * unit,
                          volume=Decimal(intent.lots) * unit)
        details = dict(estimated_at=at, fee_per_lot_usd=format(fee, "f"),
                       fee_basis="history" if fee else "unknown",
                       loss_per_lot_usd=format(unit, "f"),
                       stop_distance=format(abs(Decimal(payload["price"]) - Decimal(payload["sl"])), "f"),
                       limiting_factor=min(limits, key=limits.get) if intent.sizing == "risk_budget_usd_v1" else "fixed")
    check_exit_sizes(spec, step.id, lots, rule)
    return {**details, **({"fee_usd":format(fee*lots,"f")} if fee else {}), "lots": format(lots, "f"), "worst_risk": format(unit * lots, "f"),
            "available": format(available, "f"), "account_risk": format(total, "f"), **charges}
