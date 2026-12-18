"""Shared classification for latched trigger signals and their broker commands."""

from sqlalchemy import select

from . import models as m
from .domain import digest


def command_outcome(cmd):
    if cmd is None:
        return "not_sent"
    if cmd.state in {"accepted", "dispatched", "executing"}:
        return "pending"
    if cmd.state == "unknown":
        return "unknown"
    if cmd.state == "succeeded":
        return "confirmed"
    if cmd.state in {"rejected", "expired"}:
        result = cmd.result or {}
        if cmd.generation is None:
            return "not_sent"
        if (result.get("not_submitted") is True
                and result.get("stage") in {"file_precondition_v1", "ea_preflight_v1"}
                and result.get("intent_hash") == digest(cmd.payload)):
            return "not_sent"
        return "rejected"
    return "unverified"


def command_for(db, plan_id, version, step_id):
    return db.scalar(select(m.Command).where(m.Command.plan_id == plan_id,
        m.Command.version == version, m.Command.step_id == step_id)
        .order_by(m.Command.updated_at.desc()).limit(1))


def trigger_blocks(db, plan_id, version, step, evidence):
    """Return a blocking code unless the latched signal was clearly not sent or settled."""
    if not evidence.get("exit_triggered") or evidence.get("consumed"):
        return None
    targets = evidence.get("targets")
    if targets:
        source = db.get(m.Plan, plan_id)
        if source.state != "stopped" or not (evidence.get("window_missed") or any(
                item.get("state") in {"rejected", "expired"} for item in targets)):
            return "RECONCILIATION_REQUIRED"
        for item in targets:
            if not item.get("command_id"):
                continue
            cmd = db.get(m.Command, item["command_id"])
            if (not cmd or cmd.plan_id != plan_id or cmd.version != version
                    or cmd.state != item.get("state")
                    or cmd.state not in {"succeeded", "rejected", "expired"}
                    or (cmd.state == "succeeded" and not item.get("confirmed"))):
                return "RECONCILIATION_REQUIRED"
            if command_outcome(cmd) not in {"confirmed", "rejected", "not_sent"}:
                return "RECONCILIATION_REQUIRED"
        return None
    cmd = command_for(db, plan_id, version, step.id)
    if command_outcome(cmd) in {"not_sent", "rejected", "confirmed"}:
        return None
    return "RECONCILIATION_REQUIRED"
