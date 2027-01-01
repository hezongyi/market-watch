"""Resolve approved shares against broker minimums, including the resulting remainder."""

from decimal import Decimal
from fractions import Fraction

from .domain import fail


def fixed_lots(amount, remaining, rule):
    step, minimum = Decimal(rule["lot_step"]), Decimal(rule["lot_min"])
    rest = remaining - amount
    if (not minimum <= amount <= Decimal(rule["lot_max"]) or amount % step or
            rest < 0 or (rest and (rest < minimum or rest % step))):
        fail("SHARE_UNEXECUTABLE", "平仓数量或余仓不符合券商手数限制")
    return amount


def fractional_lots(original, remaining, intent, rule):
    step, minimum = Decimal(rule["lot_step"]), Decimal(rule["lot_min"])
    part = (Fraction(original) * Fraction(intent.original_fraction) // Fraction(step)) * step
    rest = remaining - part
    if part < minimum or rest < 0 or (rest and (rest < minimum or rest % step)):
        if intent.small_share_policy == "close_remaining" and remaining >= minimum and not remaining % step:
            return remaining
        fail("SHARE_UNEXECUTABLE", "分批数量或余仓不符合券商最小手数，请调整退出方式")
    return part


def check_exit_sizes(spec, entry, lots, rule):
    remaining = lots
    balances = {}
    if getattr(spec, "touch", False) and entry == spec.steps[0].id:
        from .portions import distribute, touch_schedule
        from .touch import allocate
        balances = {str(i): Decimal(value) for i, value in enumerate(
            allocate(lots, spec.entry_policy.parts, rule))}
    for step in spec.steps:
        before = remaining
        intent = step.intent
        if intent.action != "close" or (entry not in step.targets and intent.position_step != entry):
            continue
        if step.portions:
            from .portions import quantities
            if balances:
                touch_schedule(balances, step.portions, rule)
            else:
                quantities(lots, step.portions, rule)
        elif intent.original_fraction and remaining:
            remaining -= fractional_lots(lots, remaining, intent, rule)
        elif amount := step.target_lots.get(entry) if step.targets else intent.lots:
            remaining -= fixed_lots(Decimal(amount), remaining, rule)
        if balances and remaining < before:
            for key, quantity in distribute(before - remaining, balances, rule).items():
                balances[key] -= quantity
