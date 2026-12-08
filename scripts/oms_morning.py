"""Render a single plan and the current account inventory using authenticated read tools."""

from datetime import datetime, timezone


def timestamp(milliseconds):
    if milliseconds is None:
        return "未提供"
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat(timespec="seconds")


async def morning_note(call, account_id, plan_id):
    state = await call("trading_get_state", {"account_id": account_id})
    plan = await call("trading_get_plan", {"account_id": account_id, "plan_id": plan_id})
    facts = plan["broker_review"]
    lines = ["# 个人 OMS 晨检", "", f"计划 `{plan['id']}` · 批准版本 {plan['approved_version']} · {plan['state']}",
             f"账户币种 {state['identity']['currency']} · 券商快照 {timestamp(state['snapshot'].get('captured_at'))}",
             "", "## 实仓与保护", ""]
    orders = {o["ticket"]: o for o in state["snapshot"]["orders"]}
    offset = state["page"]["next_order_offset"]
    while offset is not None:
        page = await call("trading_get_state", {"account_id": account_id, "order_offset": offset})
        orders.update({o["ticket"]: o for o in page["snapshot"]["orders"]})
        offset = page["page"]["next_order_offset"]
    linked = {o["ticket"] for o in facts["orders"]}
    for ticket, order in orders.items():
        label = "本计划" if ticket in linked else "本账户其他订单"
        status = "挂单" if order["status"] == "pending" else "持仓"
        lines.append(f"- {label} · {status} #{ticket} · {order['symbol']} {order['order_type']} "
                     f"{order['lots']} 手 · SL {order['sl']} / TP {order['tp']}")
    if not orders:
        lines.append("当前账户快照没有持仓或挂单。")
    lines.extend(["", "## 本计划券商历史", ""])
    for order in facts["history"]:
        outcome = "已撤单" if order["status"] == "cancelled" else f"平仓价 {order.get('close_price') or '未提供'}"
        lines.append(f"- #{order['ticket']} · {order['lots']} 手 · {outcome} · 券商时间 {order['broker_time']}")
    if not facts["history"]:
        lines.append("返回范围内没有关联券商历史。")
    lines.extend(["", "## 下一动作", ""])
    spec = plan.get("approved_spec") or {}
    for step in spec.get("steps", []):
        if step["id"] in facts["next_steps"]:
            condition = step.get("condition") or {}
            lines.append(f"- {step['id']} · {step['intent']['action']} · {condition.get('kind', 'immediate')}")
    if not facts["next_steps"]:
        lines.append("无待执行步骤。")
    if spec:
        lines.append(f"停止新入场 {timestamp(spec.get('entry_deadline') or spec['expires_at'])}，"
                     f"管理截止 {timestamp(spec['expires_at'])}。")
    lines.extend(["", "## 异常与数据范围", ""])
    if not facts["complete"]:
        lines.append("- 券商快照不完整。")
    if facts["history_truncated"]:
        lines.append("- 券商返回的历史范围有限。")
    for ticket, amount in facts["quantity_difference"].items():
        lines.append(f"- #{ticket} 数量待核对，差额 {amount} 手。")
    for ticket, expected in facts["protection_conflicts"].items():
        lines.append(f"- #{ticket} 保护待核对，批准 SL {expected['sl']} / TP {expected['tp']}。")
    for command in facts["unresolved_commands"]:
        lines.append(f"- 待核对原命令 `{command}`。")
    labels = {"ACCOUNT_DISABLED": "后端交易权限已关闭", "TRADING_ALLOWED": "EA 交易权限已关闭",
              "BRIDGE_OFFLINE": "桥接离线", "SNAPSHOT_STALE": "快照过期", "RESULT_UNKNOWN": "存在未知结果"}
    lines.append("账户当前状态：" + ("、".join(labels.get(b, b) for b in state["blockers"]) or "就绪"))
    return "\n".join(lines) + "\n"
