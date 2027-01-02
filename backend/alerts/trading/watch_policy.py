"""New grants only. Never validate restored broker obligations against today's editor."""
from decimal import Decimal

from ..config import settings
from .domain import fail


def enabled(acct):
    return acct.id in settings.oms_watch_accounts


def live_watch(acct):
    """All three per-account grants are required, independently of execution."""
    return (acct.identity.get("environment") == "live" and enabled(acct)
            and acct.id in settings.oms_touch_accounts
            and acct.id in settings.oms_trend_pending_accounts)


def workflow_allowed(acct, touch):
    return acct.identity.get("environment") == "demo" or (touch and live_watch(acct))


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


def protection_revision(db, acct, plan, spec, orders, selected, at, result):
    """Allow a price guard only on verified, already owned watch fills."""
    from . import models as m
    from .coordination import pending_risk
    from .domain import FRESH_MS
    from .order_target import contract
    from .schemas import PlanSpec

    if not plan.approved_version:
        return False
    old = PlanSpec.model_validate(db.get(m.Revision, (plan.id, plan.approved_version)).spec)
    if old.touch:
        from .entry_preparation import prepared
        from .touch import facts, state

        prep = prepared(db, plan)
        data = state(db, plan, old.steps[0].id)
        if not prep or not prep.value.get("watch_v1"):
            return False
        if not data or not data.get("triggered"):
            fail("RECONCILIATION_REQUIRED", "原入场仍有挂单或未核实义务，不能切换为纯持仓管理")
        rows = facts(db, acct, plan, data)
        from .domain import order_hash
        if any(s in {"active", "unknown"} for s, _, _ in rows):
            fail("RECONCILIATION_REQUIRED", "请先核实未决票据")
        pending = [order_hash(o) for s, o, _ in rows if s == "pending"]
        if pending:
            result["excluded_pending"] = pending
        elif pending_risk(db, acct, plan):
            fail("RECONCILIATION_REQUIRED", "仍有未核实的入场义务")
        if {o["ticket"] for s, o, _ in rows if s == "position"} != {
            o["ticket"] for o in orders.values()
        }:
            fail("INCOMPLETE_SCOPE", "请重新核对已成交票据")
    elif not is_protection_version(db, plan) or not old.positions or not all(
        s.module == "protection" and s.intent.action == "modify" and (
            s.intent.sl_policy == "entry_break_even_v1" or s.intent.tp is not None
        ) for s in old.steps
    ):
        return False
    if (spec.external or spec.takeover or spec.management_rules or spec.attached
            or spec.management_end != "until_flat" or not spec.notify_ntfy
            or old.max_account_risk_usd != spec.max_account_risk_usd
            or any(item["from_plan"] != plan.id for item in selected.values())):
        return False
    guards, targets = {}, {}
    for step in spec.steps:
        alias = step.intent.position_step
        if (alias not in orders or step.after or step.trigger or step.targets
                or step.module != "protection" or step.intent.action != "modify"):
            return False
        original = old.steps[0] if old.touch else next((s for s in old.steps
            if old.positions.get(s.intent.position_step) == spec.positions[alias]), None)
        if not original or any(getattr(step.intent, k) != getattr(original.intent, k) for k in (
                "symbol", "max_deviation", "max_loss_usd", "rule_version", "max_spread")):
            fail("WATCH_POLICY", "调整保护不可变更原交易限制")
        if step.condition.kind == "immediate" and step.intent.tp is not None:
            if alias in targets or step.intent.sl is not None or step.intent.sl_policy != "fixed_v1":
                fail("WATCH_POLICY", "每票只允许一个固定止盈")
            targets[alias] = Decimal(step.intent.tp)
        else:
            check_guard(step)
            if alias in guards:
                fail("WATCH_POLICY", "每票只允许一次保本")
            guards[alias] = step
    for alias, order in orders.items():
        quote = acct.snapshot["quotes"].get(order["symbol"])
        if (targets or acct.identity["environment"] != "demo" or result.get("excluded_pending")) and (
                not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS):
            fail("QUOTE_STALE", "等待最新报价")
        if Decimal(order["sl"]) <= 0:
            fail("WATCH_POLICY", "请先核实每票有效止损")
        buy = order["order_type"] == "buy"
        direction = 1 if buy else -1
        entry = Decimal(order["open_price"])
        target = targets.get(alias, Decimal(order["tp"]))
        if target and (target - entry) * direction <= 0:
            fail("WATCH_POLICY", "固定止盈须在每票盈利方向")
        if guard := guards.get(alias):
            level = Decimal(guard.condition.threshold)
            if (guard.condition.kind != ("at_or_above" if buy else "at_or_below")
                    or level % Decimal(contract(acct, guard.intent)["tick_size"])
                    or (level - entry) * direction <= 0
                    or (target and (target - level) * direction <= 0)):
                fail("WATCH_POLICY", "保本须在每票开仓价与止盈之间")
    return True

def is_protection_version(db, plan):
    from . import models as m

    control = db.get(m.PlanControl, plan.id)
    return bool(plan.approved_version and control and
                control.facts.get("watch_protection_version") == plan.approved_version)


def cancelled_batch(db, acct, plan, old, commands):
    """Only a user pause with positive cancellation receipts permits a new review."""
    from ..storage import now_ms
    from .coordination import pending_risk
    from .domain import blockers
    from .pending_entry import cancellation_matches
    from .touch import facts, state

    data = state(db, plan, old.steps[0].id)
    if (not data or not data.get("parts") or data.get("triggered") or data.get("breach")
            or data.get("withdrawn") or data.get("resizing") or blockers(acct, now_ms())
            or acct.snapshot.get("reconcile_next_snapshot") or pending_risk(db, acct, plan)):
        return False
    current = {cmd.id: cmd for cmd in commands}
    opened = {cmd.id for cmd in commands if cmd.payload["action"] == "open"}
    if (not opened or opened != {part.get("cmd") for part in data["parts"]}
            or any(cmd.state != "succeeded" for cmd in commands)):
        return False
    rows = facts(db, acct, plan, data)
    for part, (status, order, cmd) in zip(data["parts"], rows, strict=True):
        cancel = current.get(part.get("cancel"))
        if (status != "cancelled" or not cancel or cancel.payload["action"] != "cancel"
                or cancel.payload.get("ticket") != order["ticket"] or not cancellation_matches(cmd, cancel)):
            return False
    return True


def admit_revision(db, acct, plan, spec, previous, *, draft=False):
    """An immutable, filled legacy entry is evidence, never a new entry request."""
    from .touch import admit

    baseline = previous
    if previous and spec.management_end == "until_flat" and previous.entry_deadline:
        baseline = previous.model_copy(update={"management_end": "until_flat", "expires_at": None})
    if (previous and enabled(acct) and acct.identity["environment"] == "demo"
            and plan.state in {"approved", "active", "paused_entries"}
            and not previous.touch and previous.steps and previous.schema_version == 2
            and previous.steps[0].module == "entry"
            and spec.steps[:len(previous.steps)] == previous.steps
            and spec.model_copy(update={"steps": previous.steps}) == baseline
            and len(spec.steps) > len(previous.steps)
            and _only_r_management(spec)):
        from .revisions import inspect_position

        inspect_position(db, acct, plan, spec)
        return
    admit(acct, spec, draft=draft, previous=previous)


def _only_r_management(spec):
    from .schemas import Step

    entry = spec.steps[0]
    base = {k: getattr(entry.intent, k) for k in (
        "symbol", "rule_version", "max_loss_usd", "max_spread", "max_deviation")}
    guards = 0
    for step in spec.steps[1:]:
        threshold = step.condition.threshold
        if not threshold or Decimal(threshold) <= 0:
            return False
        if step.module == "protection":
            guards += 1
            action = dict(action="modify", sl_policy="entry_break_even_v1")
        elif step.module == "exit" and step.intent.close_remaining:
            action = dict(action="close", close_remaining=True)
        elif step.module == "exit" and step.intent.original_fraction:
            action = dict(action="close", original_fraction=step.intent.original_fraction)
        else:
            return False
        if step.after not in (None, entry.id):
            return False
        expected = Step(
            id=step.id, rule_id=step.rule_id, module=step.module, after=step.after,
            condition=dict(kind="at_or_above", source="mt4_r_v1", threshold=threshold,
                           market=step.condition.market),
            intent=dict(**base, position_step=entry.id, **action),
        )
        if step != expected:
            return False
    return guards <= 1
