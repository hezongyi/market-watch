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
    total, replaced = exposure(acct, {replacing["ticket"]} if replacing else set(), at)
    total -= replaced
    available = min(Decimal(intent.max_loss_usd), Decimal(spec.max_account_risk_usd) - total)
    if spec.group_budget_usd:
        available = min(available, Decimal(spec.group_budget_usd))
    unit, _ = entry_exposure(acct, intent, {**payload, "lots": "1"}, rule, at)
    fee = Decimal(0)
    cap = Decimal(intent.lots)
    if spec.opening_policy and step.module=="entry":
        from .opening_policy import fee_usd
        fee=fee_usd(acct,spec.opening_policy,1,at)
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
    check_exit_sizes(spec, step.id, lots, rule)
    return {**({"fee_usd":format(fee*lots,"f")} if fee else {}), "lots": format(lots, "f"), "worst_risk": format(unit * lots, "f"),
            "available": format(available, "f"), "account_risk": format(total, "f")}
