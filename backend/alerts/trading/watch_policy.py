"""New grants only. Never validate restored broker obligations against today's editor."""
from decimal import Decimal

from ..config import settings
from .domain import fail


def enabled(acct):
    return acct.id in settings.oms_watch_accounts


def validate(acct, spec, previous=None):
    if not enabled(acct):
        return
    if spec.entry_draft_v1:
        # Incomplete forms cannot execute. The normalized spec is checked again at approval.
        return
    old = {s.id: s for s in previous.steps} if previous else {}
    changed = [s for s in spec.steps if s != old.get(s.id)]
    if spec.pending_scale and (not previous or previous.pending_scale != spec.pending_scale):
        fail("WATCH_POLICY", "新计划暂不开放自动加仓")
    if (spec.positions or spec.external) and not spec.touch:
        # Only the batch review has the verified old assignments, rule states
        # and alias mapping needed to compare a handoff.
        return
    if any(s.module == "add" or s.condition.scale for s in changed):
        fail("WATCH_POLICY", "暂不开放新增自动加仓")
    entries = [s for s in spec.steps if s.intent.action == "open" and s.module != "add"]
    if spec.management_rules and (not previous or spec.management_rules != previous.management_rules):
        fail("WATCH_POLICY", "接管不得夹带新的自动策略")
    automated = [s for s in changed if not (
        s.condition.kind == "immediate" and s.intent.action in {"close", "cancel", "modify"}
    )]
    if not entries:
        if automated:
            fail("WATCH_POLICY", "接管仅支持原仓与手动减险")
        return
    if previous and not automated and previous.notify_ntfy == spec.notify_ntfy:
        return
    if not spec.touch or len(entries) != 1 or len(spec.steps) > 2 or not spec.notify_ntfy:
        fail("WATCH_POLICY", "仅开放趋势线触价挂单、固定止损和可选的一次保本")
    entry = entries[0]
    order = entry.intent
    signal = entry.condition.signal
    rolling = signal and signal.trend_pending_v1
    buy = order.order_type == "buy_stop"
    if (entry.module != "entry" or order.order_type not in {"buy_stop", "sell_stop"}
            or not rolling or signal.basis != "trend" or signal.multiplier
            or signal.timeframe not in {"H1", "H4", "D1"}
            or signal.direction != ("above" if buy else "below")
            or rolling.missed != "wait" or rolling.invalidation or entry.initial_stop_v1
            or order.sizing != "fixed_lots_v1" or Decimal(order.sl or 0) <= 0
            or spec.template_source or spec.opening_policy or spec.add_deadline or spec.max_adds):
        fail("WATCH_POLICY", "请按 H1、H4 或 D1 趋势线触价挂单重建，使用固定手数及固定止损")
    if len(spec.steps) > 1:
        guard = spec.steps[1]
        check_guard(guard)
        if guard.intent.position_step != entry.id or guard.condition.kind != (
                "at_or_above" if buy else "at_or_below"):
            fail("WATCH_POLICY", "请核对保本方向和首仓归属")
        if order.tp and Decimal(order.tp) > 0 and (
                (Decimal(order.tp) - Decimal(guard.condition.threshold)) * (1 if buy else -1) <= 0):
            fail("WATCH_POLICY", "止盈必须比保本触发价更远")


def check_guard(step):
    if (step.module != "protection" or step.condition.source != "mt4_exit_v1"
            or step.condition.kind not in {"at_or_above", "at_or_below"}
            or step.intent.action != "modify" or step.intent.sl_policy != "entry_break_even_v1"
            or step.intent.tp is not None or step.intent.sl is not None or step.targets
            or Decimal(step.condition.threshold or 0) <= 0):
        fail("WATCH_POLICY", "只支持一次按价格触发的保本")
