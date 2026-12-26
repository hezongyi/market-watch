"""Stable read-only results shared by history and workflow, independent of UI language."""

LEGACY_LABELS = {
    "released": "已解除管理", "transferred": "已转交", "archived": "已归档",
    "closed": "已平仓", "entry_refused": "未成交 · 券商拒绝",
    "user_stopped": "未成交 · 主动停止", "user_cancelled": "未成交 · 主动取消",
    "withdrawn": "未成交 · 挂单已撤销", "unfilled": "未触发 · 到期结束",
    "opening_skipped": "未成交 · 开市错过入场",
    "ended": "已结束",
}


def outcome_code(kind, payload):
    if kind != "plan_expired":
        return {
            "management_released": "released", "position_transferred": "transferred",
            "plan_archived": "archived", "plan_completed": "closed",
        }.get(kind, "ended")
    reason = payload.get("reason")
    if reason in ("entry_refused", "user_stopped", "opening_skipped"):
        return reason
    if reason == "user_cancelled" and not payload.get("ticket"):
        return "user_cancelled"
    if payload.get("entry_cancelled") or reason == "entry_expired":
        return "withdrawn"
    return {"entry_deadline": "unfilled", "verified_flat": "closed"}.get(reason, "ended")


def matches_outcome(item, selected):
    if item.get("voided") or selected == "voided":
        return selected == "voided" and bool(item.get("voided"))
    code = item["outcome_code"]
    if selected == "unfilled":
        return code in {"unfilled", "opening_skipped", "user_cancelled", "user_stopped", "withdrawn", "entry_refused"}
    if selected == "cancelled":
        return code in {"user_stopped", "user_cancelled", "withdrawn"}
    return code == ("entry_refused" if selected == "rejected" else selected)

def withdrawal_reason(payload, evidence, flags, version):
    """Only attribute a confirmed cancellation to a matching ticket or explicit instruction."""
    ticket = payload.get("ticket")
    if payload.get("reason") == "user_cancelled":
        return "manual"
    if payload.get("reason") == "entry_expired":
        return "deadline"
    if not ticket:
        return None
    for fact in evidence:
        if fact.get("ticket") != ticket or not fact.get("confirmed") or fact.get("filled") is not False:
            continue
        if fact.get("reason") == "entry_expired":
            return "deadline"
        if fact.get("reason") == "entry_cancelled" and version and flags.get("cancel_entry") == version:
            return "manual"
    return None
