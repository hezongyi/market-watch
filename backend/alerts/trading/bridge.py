"""Fenced bridge session and write-ahead dispatch. No resend of uncertain calls."""

import secrets

from sqlalchemy import select

from ..storage import now_ms
from . import models as m
from .domain import ACTIVE, TERMINAL, check_intent, digest, fail
from .service import event


def connect(db, acct, token):
    if not secrets.compare_digest(acct.token_hash, digest_token(token)):
        fail("FORBIDDEN", "Invalid bridge credential")
    if acct.observed_at and now_ms() - acct.observed_at < 20_000:
        fail("BRIDGE_BUSY", "An executor is already connected; wait for its session to expire")
    acct.generation += 1
    # Once dispatched, absence of a receipt cannot prove that the broker did nothing.
    for cmd in db.scalars(select(m.Command).where(m.Command.account_id == acct.id,
                             m.Command.state.in_({"dispatched", "executing"}))):
        cmd.state = "unknown"
        cmd.updated_at = now_ms()
        event(db, acct, "command_unknown", {"reason": "executor_reconnected"}, command_id=cmd.id, plan_id=cmd.plan_id)
    acct.observed_at = now_ms()
    acct.sequence = 0
    return acct.generation


def digest_token(token):
    import hashlib
    return hashlib.sha256(token.encode()).hexdigest()


def fence(acct, generation):
    if generation != acct.generation:
        fail("STALE_EXECUTOR", "Executor generation has been superseded")


def sync(db, acct, generation, snapshot):
    fence(acct, generation)
    if snapshot.identity.model_dump() != acct.identity:
        fail("IDENTITY_MISMATCH", "Broker/server/login/environment/currency/terminal must match binding")
    if snapshot.sequence <= acct.sequence:
        fail("SNAPSHOT_SEQUENCE", "Snapshot is old or repeated")
    if not 0 <= now_ms() - snapshot.captured_at <= 15_000:
        fail("SNAPSHOT_STALE", "Snapshot capture time must be recent UTC")
    acct.snapshot = snapshot.model_dump(mode="json")
    acct.sequence = snapshot.sequence
    acct.observed_at = now_ms()


def dispatch(db, acct, generation):
    fence(acct, generation)
    if db.scalar(select(m.Command.id).where(m.Command.account_id == acct.id,
                       m.Command.state.in_({"unknown", "dispatched", "executing"}))):
        return None
    cmd = db.scalar(select(m.Command).where(m.Command.account_id == acct.id,
                       m.Command.state == "accepted").order_by(m.Command.updated_at).limit(1))
    if not cmd:
        return None
    if cmd.expires_at <= now_ms():
        cmd.state = "expired"
        cmd.updated_at = now_ms()
        return None
    plan = db.get(m.Plan, cmd.plan_id)
    if plan.state == "stopped" or (plan.state == "paused_entries" and cmd.payload["action"] == "open"):
        cmd.state = "rejected"
        cmd.result = {"reason": "plan_stopped_before_dispatch"}
        return None
    rev = db.get(m.Revision, (cmd.plan_id, cmd.version))
    from ..capabilities.context import CapabilityError
    try:
        check_intent(acct, cmd.payload, now_ms(), risk_limit=rev.spec["max_account_risk_usd"])
    except CapabilityError as error:
        cmd.state = "rejected"
        cmd.result = error.result()
        event(db, acct, "command_rejected", error.result(), command_id=cmd.id, plan_id=cmd.plan_id)
        return None
    cmd.state, cmd.generation, cmd.updated_at = "dispatched", generation, now_ms()
    event(db, acct, "command_dispatched", {"generation": generation}, command_id=cmd.id, plan_id=cmd.plan_id)
    return {"type": "command", "command_id": cmd.id, "request_id": cmd.request_id,
            "intent_hash": digest(cmd.payload), "generation": generation, "identity": acct.identity,
            "expires_at": cmd.expires_at, "payload": cmd.payload}


def receipt(db, acct, generation, body):
    fence(acct, generation)
    cmd = db.get(m.Command, body.command_id)
    if not cmd or cmd.account_id != acct.id:
        fail("NOT_FOUND", "Unknown bridge command")
    if cmd.state == "accepted" or cmd.generation is None:
        fail("INVALID_RECEIPT", "Command has never been dispatched")
    evidence = body.model_dump(mode="json")
    event(db, acct, "bridge_receipt", evidence, key="receipt:" + digest(evidence),
          command_id=cmd.id, plan_id=cmd.plan_id, occurred_at=body.occurred_at)
    # Late generation receipts and contradictory final results only append evidence.
    recovered = (cmd.state == "unknown" and body.evidence.get("journal_recovered") is True
                 and body.evidence.get("broker_verified") is True
                 and body.evidence.get("intent_hash") == digest(cmd.payload))
    if (cmd.generation != generation and not recovered) or cmd.state in TERMINAL:
        return
    if cmd.state == "unknown" and body.state != "unknown":
        # Explicit result query must return durable terminal journal + broker facts.
        if not body.evidence.get("journal_recovered") or not body.evidence.get("broker_verified"):
            return
    if body.state == "succeeded" and not body.evidence.get("broker_verified"):
        fail("INVALID_RECEIPT", "Success requires broker-verified facts")
    if body.state == "succeeded":
        from .schemas import Order

        fact = Order.model_validate(body.evidence.get("order"))
        if fact.symbol != cmd.payload["symbol"] or body.evidence.get("intent_hash") != digest(cmd.payload):
            fail("INVALID_RECEIPT", "Broker evidence does not match the dispatched intent")
    cmd.state, cmd.result, cmd.updated_at = body.state, body.evidence, now_ms()


def expire_commands(db, acct):
    for cmd in db.scalars(select(m.Command).where(m.Command.account_id == acct.id,
                               m.Command.state.in_(ACTIVE - {"unknown"}), m.Command.expires_at < now_ms())):
        cmd.state = "expired" if cmd.state == "accepted" else "unknown"
        cmd.updated_at = now_ms()
        event(db, acct, "command_" + cmd.state, {"reason": "deadline"}, command_id=cmd.id, plan_id=cmd.plan_id)
