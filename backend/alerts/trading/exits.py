"""Resolve approved shares against broker minimums, including the resulting remainder."""

from decimal import ROUND_DOWN, Decimal

from .domain import fail


def fractional_lots(original, remaining, intent, rule):
    step, minimum = Decimal(rule["lot_step"]), Decimal(rule["lot_min"])
    part = ((original * Decimal(intent.original_fraction)) / step).to_integral_value(rounding=ROUND_DOWN) * step
    rest = remaining - part
    if part < minimum or rest < 0 or (rest and (rest < minimum or rest % step)):
        if intent.small_share_policy == "close_remaining" and remaining >= minimum and not remaining % step:
            return remaining
        fail("SHARE_UNEXECUTABLE", "分批数量或余仓不符合券商最小手数，请调整退出方式")
    return part


def check_exit_sizes(spec, entry, lots, rule):
    remaining = lots
    for step in spec.steps:
        intent = step.intent
        if (intent.position_step == entry or entry in step.targets) and intent.original_fraction and remaining:
            remaining -= fractional_lots(lots, remaining, intent, rule)
