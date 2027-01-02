"""Approved position anchors and reusable executable-price conditions."""

from decimal import Decimal

from sqlalchemy import select

from . import models as m
from .domain import fail, order_hash
from .order_target import contract


def attachment(db, acct, plan, spec):
    from .positions import require_unclaimed
    ref = spec.attached
    require_unclaimed(db,acct,ref.ticket,plan.id)
    order = next((o for o in acct.snapshot["orders"] if o["ticket"] == ref.ticket), None)
    anchor_state = db.get(m.ConditionState, (plan.id, plan.version, "holding"))
    anchor = (anchor_state.evidence.get("anchor") if anchor_state else None) or {}
    legacy_approval = (bool(anchor) and ref.expected_order_hash == order_hash(anchor, legacy=True)
                       and order is not None and order_hash(order) == order_hash(anchor))
    if (not order or order["status"] != "position" or order["symbol"] != ref.symbol
            or (order_hash(order) != ref.expected_order_hash and not legacy_approval)
            or Decimal(order["sl"]) <= 0):
        fail("TICKET_CONFLICT", "持仓已变化或缺少止损，请重新选择")
    if db.scalar(select(m.Assignment.position_id).join(m.Position, m.Assignment.position_id == m.Position.id)
            .where(m.Position.account_id == acct.id, m.Position.ticket == ref.ticket,
                   m.Assignment.plan_id != plan.id, m.Assignment.ended_at.is_(None))):
        fail("MANAGEMENT_CONFLICT", "该持仓已有管理关系，请从原计划调整或转交")
    for other in db.scalars(select(m.Plan).where(m.Plan.account_id == acct.id, m.Plan.id != plan.id,
                            m.Plan.state.in_(["approved", "active", "paused_entries", "expiring"]))):
        revision = db.get(m.Revision, (other.id, other.approved_version))
        if not revision:
            continue
        bound = revision.spec.get("attached") or {}
        if bound.get("ticket") == ref.ticket or any(
            row.evidence.get("ticket") == ref.ticket for row in db.scalars(select(m.ConditionState).where(
                m.ConditionState.plan_id == other.id, m.ConditionState.version == other.approved_version))
        ):
            fail("MANAGEMENT_CONFLICT", "已有计划管理该持仓，请先停止原计划的动态管理")
    for step in spec.steps:
        rule = contract(acct, step.intent)
        if step.condition.source == "mt4_r_v1":
            sign = 1 if order["order_type"] == "buy" else -1
            if sign * (Decimal(order["open_price"]) - Decimal(order["sl"])) <= 0:
                fail("ORIGINAL_R_UNKNOWN", "当前止损已保本，无法确定接管时的风险距离，请使用价格条件")
    from .exits import fractional_lots

    total = remaining = Decimal(order["lots"])
    for step in spec.steps:
        intent = step.intent
        if intent.action != "close":
            continue
        if intent.original_fraction:
            remaining -= fractional_lots(total, remaining, intent, rule)
        elif intent.close_remaining:
            remaining = Decimal(0)
        else:
            lots = Decimal(intent.lots)
            if lots < Decimal(rule["lot_min"]) or lots % Decimal(rule["lot_step"]):
                fail("LOT_STEP", "平仓量不符合券商合约")
            remaining -= lots
        if remaining < 0 or (remaining and remaining < Decimal(rule["lot_min"])):
            fail("SHARE_UNEXECUTABLE", "计划平仓数量超过余仓或余仓低于最小手数")
    return order


def level_observation(order, quote, condition):
    sign = 1 if order["order_type"] == "buy" else -1
    side = "bid" if sign == 1 else "ask"
    if not quote.get(side):
        fail("QUOTE_STALE", "等待获批报价侧")
    value = Decimal(quote[side])
    if condition.source == "mt4_r_v1":
        stop = order.get("risk_sl", order["sl"])
        if stop is None:
            fail("ORIGINAL_R_UNKNOWN", "未指定初始止损")
        risk = sign * (Decimal(order["open_price"]) - Decimal(stop))
        if risk <= 0:
            fail("ORIGINAL_R_UNKNOWN", "无法确定初始风险距离")
        value = sign * (value - Decimal(order["open_price"])) / risk
    limit = Decimal(condition.threshold)
    hit = value >= limit if condition.kind == "at_or_above" else value <= limit
    if hit:
        return {"price": str(value), "observed_at": quote["observed_at"],
                "threshold": condition.threshold, "source": condition.source,
                **({"revision_id": quote["revision_id"], "quote_side": side} if quote.get("revision_id") else {})}
    return None


def reconcile_holding(db, acct, plan):
    from ..capabilities.context import CapabilityError
    from .events import event
    from .order_positions import remaining_position
    from .reconciliation import matches

    row = db.get(m.ConditionState, (plan.id, plan.approved_version, "holding"))
    if not row or not row.evidence.get("anchor"):
        plan.state = "stopped"
        event(db, acct, "management_blocked", {"reason": "missing_anchor"}, plan_id=plan.id)
        return False
    if acct.snapshot.get("reconcile_next_snapshot"):
        return False
    anchor = row.evidence["anchor"]
    try:
        ticket, qty, commands = remaining_position(db, plan.id, plan.approved_version, anchor)
        expected = anchor
        for cmd in commands:
            if cmd.payload.get("ticket") == ticket and cmd.payload["action"] == "modify":
                expected = cmd.result["order"]
            if cmd.result.get("remaining_ticket") == ticket:
                expected = cmd.result["remaining_order"]
        live = next((o for o in acct.snapshot["orders"] if o["ticket"] == ticket), None)
        if not live:
            # A partial close before takeover can be identical in quantity to
            # the managed remainder. Only verified settlement may mark it flat.
            closed = db.scalar(select(m.Position.id).join(m.Assignment,
                (m.Assignment.position_id == m.Position.id) & (m.Assignment.account_id == m.Position.account_id))
                .where(m.Position.account_id == acct.id, m.Position.status == "closed",
                       m.Assignment.plan_id == plan.id, m.Assignment.version == plan.approved_version))
            if closed:
                fail("POSITION_CLOSED", "Closed by verified broker settlement")
            fail("POSITION_UNVERIFIED", "Missing broker position")
        if (live["status"] != "position" or not matches(expected, live) or Decimal(live["lots"]) != qty
                or Decimal(live["sl"]) <= 0 or any(Decimal(live[k]) != Decimal(expected[k])
                                                    for k in ("sl", "tp", "open_price"))):
            fail("MANUAL_POSITION_CONFLICT", "Position changed outside plan")
        row.evidence = {**row.evidence, "ticket": ticket, "lots": str(qty), "status": "managing",
                        "current_sl": live["sl"], "reason": None}
        return True
    except CapabilityError as exc:
        done = exc.code == "POSITION_CLOSED"
        plan.state = "completed" if done else "stopped"
        row.evidence = {**row.evidence, "status": "completed" if done else "needs_review", "reason": exc.code}
        event(db, acct, "plan_completed" if done else "management_blocked",
              {"reason": exc.code}, plan_id=plan.id)
        return False


def next_action(plan, spec, state, commands, conditions):
    from ..storage import now_ms
    from .candle_capture import capture_period as period
    from .domain import ACTIVE

    if any(c.state == "unknown" for c in commands):
        return {"next": "核对原指令结果"}
    if plan.state not in {"active", "expiring", "paused_entries"}:
        return {}
    if state.get("stop_cancel"):
        if state.get("status")=="needs_review":
            return {"next":"撤换结果待核对，请检查原挂单和成交记录"}
        if state.get("cancelling"):
            return {"next":"正在核对旧单，确认撤销后再挂"}
        return {"next":"原挂单已撤，等待止损和手数满足执行条件"}
    if any(c.state in ACTIVE for c in commands):
        return {"next": "等待券商回执"}
    if state.get("status") == "needs_review":
        return {"next": "核对券商订单和保护"}
    if state.get("waiting_for"):
        return {"next": "等待恢复后重新核对"}
    first = spec.get("steps", [None])[0]
    if (spec.get("entry_policy") or {}).get("mode") == "touch_v1":
        touch = state.get("touch") or {}
        if touch.get("triggered") or state.get("filled"):
            return {"next": "核对已成交持仓、止损和券商余单"}
        if plan.state == "paused_entries":
            return {"next": "已暂停入场，核对券商挂单"}
        if state.get("reason") == "ENTRY_LEVEL_PASSED":
            return {"next": "等待价格回到可挂单侧"}
        if state.get("ticket") or any(((c.result or {}).get("order") or {}).get("status") == "pending"
                                      for c in commands if c.version == plan.approved_version and c.state == "succeeded"):
            return {"next": "核对长期挂单，等待券商触价成交"}
        return {"next": "等待有效目标及合法挂单条件"}
    cutoff = spec.get("entry_deadline") or spec["expires_at"]
    signal = (first.get("condition") or {}).get("signal") if first else None
    if signal and signal.get("trend_pending_v1") and not state.get("anchor"):
        if state.get("cancelling"):
            return {"next": "等待原票撤单确认"}
        if state.get("reprice_id"):
            return {"next": "等待券商确认改价"}
        if state.get("status") == "needs_review":
            return {"next": "请核对挂单与券商记录"}
        if state.get("reason") == "ENTRY_LEVEL_PASSED":
            return {"next": "等待价格回到可挂单侧"}
        if plan.state == "active":
            following = min(period(now_ms(),signal["timeframe"],signal["calendar"])[1],
                            cutoff // 60000 * 60000)
            return {"next": "持续核对原票，换柱更新目标" if state.get("ticket") else "等待趋势线滚动挂单条件满足",
                    "next_at":following}
    if signal and not state.get("anchor") and not any(c.step_id == first["id"] for c in commands):
        if plan.state == "paused_entries":
            return {"next": "已暂停入场"}
        frozen = state.get("frozen_trigger")
        if frozen:
            return {"next": f"收盘已确认 {frozen['close']} · 等待可执行报价", "next_at": frozen["execution_deadline"]}
        intent = first["intent"]
        if intent["order_type"].endswith("_stop"):
            return {"next": f"等待提交突破挂单 · {intent['price']}"}
        comparison = "高于" if signal["direction"] == "above" else "低于"
        action = "买入" if intent["order_type"] == "buy" else "卖出"
        target = intent['price']
        if signal.get("basis") in {"trend", "sma20_v1"}:
            comparison = "上穿" if signal["direction"] == "above" else "下穿"
            target = "趋势线" if signal["basis"] == "trend" else "SMA20"
            if signal.get("multiplier"):
                target += (" + " if signal["direction"] == "above" else " − ") + (
                    f"{signal['multiplier']} × ATR{signal.get('offset_atr_period') or 14}")
        return {"next": f"等待 {signal['timeframe']} 收盘{comparison} {target} 后市价{action}",
                "next_at": min(period(now_ms(), signal["timeframe"], signal["calendar"])[1], cutoff)}
    if (first and first.get("module") == "entry"
            and first.get("intent", {}).get("action") == "open"
            and first["intent"].get("order_type") not in {"buy", "sell"}
            and not (first.get("condition") or {}).get("capture")):
        entry = next((c for c in commands if c.version == plan.approved_version
                      and (c.id==state["entry_command_id"] if state.get("entry_command_id") else c.step_id == first["id"])), None)
        cancel = next((c for c in commands if c.version == plan.approved_version
                       and c.step_id == "entry-cancel"), None)
        if cancel and cancel.state in ACTIVE:
            return {"next": "等待撤单确认"}
        if cancel and cancel.state == "succeeded":
            return {"next": "挂单已撤销"}
        if entry and entry.state in {"rejected", "expired"}:
            return {"next": "入场被拒，请核对原因"}
        if state.get("status") == "entry_failed":
            return {"next": "入场被拒，请核对原因"}
        order = ((entry.result or {}).get("order") or {}) if entry else {}
        if order.get("status") == "pending":
            cutoff = entry.payload.get("pending_until") or cutoff
            if signal and signal.get("trend_pending_v1") and state.get("verified_price"):
                order = dict(order, open_price=state["verified_price"])
            label = order["order_type"].replace("_", " ").title()
            retest = (spec.get("opening_policy_v3") or spec.get("opening_policy_v2")) and first["intent"]["order_type"].endswith("_stop") and order["order_type"].endswith("_limit")
            action = "等待回踩成交" if retest else "等待挂单成交"
            if now_ms() >= cutoff:
                return {"next": "到期撤单"}
            if root:=first.get("initial_stop_v1"):
                ref=["当前","上一根","前两根","前三根"][root["shift"]]
                return {"next":f"{action} · 已挂 {label} {order['open_price']} · {order['lots']} 手，止损 {order['sl']}，随 {root['timeframe']} {ref} K 线更新",
                        "next_at":cutoff}
            return {"next": f"{action} · #{order['ticket']} {label} @ {order['open_price']}",
                    "next_at": cutoff}
    capture = next((s["condition"]["capture"] for s in spec["steps"]
                    if (s.get("condition") or {}).get("capture")), None)
    if capture:
        if not state.get("filled") and (plan.state != "active" or now_ms() >= cutoff):
            return {"next": "等待撤单确认" if state.get("ticket") else "已暂停入场"}
        start = state.get("trigger_bar_start")
        if start is not None and state.get("filled") and not state.get("protection_status"):
            return {"next": "确认突破柱保护", "next_at": period(start, capture["timeframe"], capture["calendar"])[1]}
        if not state.get("filled"):
            if capture.get("trigger") == "close":
                frozen = state.get("frozen_trigger")
                if frozen:
                    return {"next": "收盘突破已确认，等待市价执行", "next_at": frozen["execution_deadline"]}
                action = "上破前高后买入" if first["intent"]["order_type"] == "buy_stop" else "下破前低后卖出"
                opt = capture.get("entry_offset_v1") or dict(enabled=True, multiplier="0.3",period=14)
                label = f"含 {opt['multiplier']} ATR{opt['period']}" if opt["enabled"] else "无偏移"
                return {"next": f"等待 {capture['timeframe']} 收盘{action} · {label}",
                        "next_at": min(period(now_ms(), capture["timeframe"], capture["calendar"])[1], cutoff)}
            if state.get("triggered"):
                return {"next": "核对补入条件"}
            end = period(now_ms(), capture["timeframe"], capture["calendar"])[1]
            return {"next": "到期撤单" if end >= cutoff else "收盘更新挂单", "next_at": min(end, cutoff)}
    done = {c.step_id for c in commands} | {c.step_id for c in conditions if c.evidence.get("consumed")}
    for step in spec["steps"]:
        condition = step.get("condition") or {}
        if step["id"] in done or condition.get("kind") not in {"at_or_above", "at_or_below"}:
            continue
        target = condition["threshold"] + ("R" if condition["source"] == "mt4_r_v1" else "")
        direction = "≥" if condition["kind"] == "at_or_above" else "≤"
        intent = step["intent"]
        label = "保本" if intent["action"] == "modify" else ("平余仓" if intent.get("close_remaining") else "减仓")
        return {"next": f"{direction} {target} · {label}"}
    return {"next": "等待平仓确认"}
