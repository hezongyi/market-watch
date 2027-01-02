"""Transactional event journal and notification outbox for the account being modified."""

from sqlalchemy import select

from ..storage import uid
from . import models as m


def event(db, acct, kind, payload, *, plan_id=None, command_id=None, key=None, occurred_at=None):
    key = key or uid()
    if db.scalar(
        select(m.Event.id).where(m.Event.account_id == acct.id, m.Event.source_key == key)
    ):
        return
    if kind in {
        "plan_approved",
        "plan_applied",
        "plan_control",
        "handoff_completed",
        "command_succeeded",
        "command_rejected",
        "command_unknown",
    }:
        from ..publication_wakeup import OMS_CHANNEL, notify

        notify(db, OMS_CHANNEL, acct.id)
    ident = uid()
    db.add(
        m.Event(
            id=ident,
            account_id=acct.id,
            source_key=key,
            plan_id=plan_id,
            command_id=command_id,
            kind=kind,
            payload=payload,
            occurred_at=occurred_at,
        )
    )
    from .order_links import record_event

    record_event(
        db, acct, event_id=ident, kind=kind, payload=payload, plan_id=plan_id, command_id=command_id
    )
    results = {
        "handoff_completed": "模拟持仓已转交",
        "plan_completed": "模拟计划已平仓",
        "broker_entry_filled": "模拟挂单已成交",
        "plan_expired": "模拟计划已到期",
        "capture_protected": "模拟持仓保护已确认",
    }
    results["market_rule_recovered"] = "行情已恢复，计划已重新评估"
    if kind in results or kind in {
        "protection_missed",
        "market_rule_blocked",
        "command_succeeded",
        "command_rejected",
        "command_unknown",
        "management_blocked",
        "protection_changed",
        "broker_action_blocked",
    }:
        from ..storage import Notification, Outbox

        labels = {
            **results,
            "protection_missed": "一次保护已过执行期限，请核对原止损",
            "market_rule_blocked": "行情缺口影响计划，请核对值守记录",
            "command_succeeded": "券商已确认模拟交易",
            "command_rejected": "模拟交易已拒绝",
            "command_unknown": "模拟交易结果未知，请用 MT4 核对",
            "management_blocked": "模拟计划管理已停止",
            "protection_changed": "券商保护与计划不一致，已暂停新增入场",
            "broker_action_blocked": "计划的券商操作受阻，请核对持仓或挂单",
        }
        plan_row = db.get(m.Plan, plan_id) if plan_id else None
        revision = (
            db.get(m.Revision, (plan_id, plan_row.approved_version))
            if plan_row and plan_row.approved_version
            else None
        )
        from .watch_policy import is_protection_version

        protection = bool(plan_row and is_protection_version(db, plan_row))
        if protection and kind == "command_succeeded" and command_id:
            command = db.get(m.Command, command_id)
            if (
                command
                and command.payload.get("action") == "modify"
                and not command.payload.get("price")
            ):
                return
        if (
            revision
            and revision.spec.get("entry_policy")
            and kind in {"command_succeeded", "broker_entry_filled"}
        ):
            from .entry_preparation import prepared

            grant = prepared(db, plan_row)
            if grant and grant.value.get("watch_v1"):
                # Keep every underlying event. Group success messages after reconciliation.
                command = db.get(m.Command, command_id) if command_id else None
                if kind == "broker_entry_filled" or (
                    command
                    and (
                        command.payload.get("action") == "open"
                        or (
                            command.payload.get("action") == "modify"
                            and command.payload.get("price")
                        )
                    )
                ):
                    return
                if command and command.payload.get("action") == "modify":
                    return
        if (
            kind == "command_succeeded"
            and revision
            and any(
                s["condition"].get("capture") for s in revision.spec["steps"] if s.get("condition")
            )
        ):
            command = db.get(m.Command, command_id)
            if command and command.payload.get("order_type") != "sell":
                return
        if (
            kind == "management_blocked"
            and revision
            and (revision.spec.get("entry_policy") or protection)
            and plan_row.state == "active"
        ):
            labels[kind] = "模拟计划规则受阻，其他值守继续"
        if kind == "broker_action_blocked" and payload.get("action") == "withdraw_pending":
            labels[kind] = "已核实风险超限，正在撤销首仓挂单，请核对结果"
        if kind == "management_blocked" and plan_row and plan_row.state == "paused_entries":
            labels[kind] = "模拟计划已暂停入场，请核对依据"
        note = Notification(
            id=ident,
            kind="trading",
            signal_id=None,
            status="pending"
            if revision and revision.spec.get("notify_ntfy", False)
            else "recorded",
            payload={
                "title": labels[kind]
                if acct.identity["environment"] == "demo"
                else labels[kind].replace("模拟", "实盘"),
                "message": (
                    (payload.get("message") or "")
                    + " 请打开交易记录核对。确认收到通知不会批准或执行交易。"
                ).strip(),
                "context": {
                    "trading_account_id": acct.id,
                    "plan_id": plan_id,
                    "command_id": command_id,
                    "trading_event_id": ident,
                },
                "severity": "info" if kind in results or kind == "command_succeeded" else "warning",
            },
        )
        db.add(note)
        db.flush()
        if note.status == "pending":
            db.add(Outbox(notification_id=note.id))
