"""Fenced bridge session and write-ahead dispatch. No resend of uncertain calls."""

import secrets

from sqlalchemy import select

from ..storage import now_ms
from . import models as m
from . import order_reports
from .broker_contract import fence
from .broker_contract import minute_early as minute_early
from .domain import fail
from .events import event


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


def sync(db, acct, generation, snapshot, *, sessions=None):
    fence(acct, generation)
    if any(acct.identity.get(k) != v for k, v in snapshot.identity.model_dump().items()):
        fail("IDENTITY_MISMATCH", "Broker/server/login/environment/currency/terminal must match binding")
    if snapshot.sequence <= acct.sequence:
        fail("SNAPSHOT_SEQUENCE", "Snapshot is old or repeated")
    if not 0 <= now_ms() - snapshot.captured_at <= 15_000:
        fail("SNAPSHOT_STALE", "Snapshot capture time must be recent UTC")
    from .workflow_actions import WORKFLOW_FORMAT
    incoming = snapshot.model_dump(mode="json", exclude_none=False)
    # Server-owned stamp: clients cannot declare the gateway's reader version.
    incoming["gateway_workflow"] = WORKFLOW_FORMAT
    from . import broker_sessions
    broker_sessions.sync(db, acct, incoming, sessions)
    broker_sessions.carry_halts(acct,incoming)
    if acct.snapshot.get("opening_fee_rates"):
        incoming["opening_fee_rates"]=acct.snapshot["opening_fee_rates"]
    broker_sessions.retain_quotes(acct,incoming,generation)
    # Pydantic defaults serve old UI readers, but missing fees are not zero.
    for collection in ("orders", "history"):
        for raw, order in zip(getattr(snapshot, collection), incoming[collection], strict=True):
            for field in {"commission", "profit", "swap"} - raw.model_fields_set:
                order.pop(field, None)
    minutes = incoming.pop("btc_minutes", [])
    batches = incoming.pop("mt4_minutes", {})
    if minutes:
        batches["BTCUSD"] = minutes
    if batches and "dukascopy" in acct.identity["broker"].lower() and incoming["broker_online"]:
        from ..config import settings
        from .btc_feed import save_minutes

        for symbol, rows in batches.items():
            if symbol in incoming["quotes"]:
                save_minutes(db, acct.id, rows, incoming["captured_at"], symbol,
                             recover=acct.identity["environment"] == "demo" and
                             acct.id in settings.oms_gateway_accounts and
                             f"{acct.id}:{symbol}" in settings.oms_recovery_pairs)
    # Floating profit changes every tick. Reconcile only structural/snapshot coverage changes.
    def inventory(snap):
        return [(o["ticket"], o.get("open_time") or o["broker_time"], o.get("comment"),
                 o["status"], o["lots"], o["sl"], o["tp"], o["open_price"], o.get("expiration"),o.get("commission"))
                for o in snap.get("orders", [])]

    receipt_pending = acct.snapshot.get("reconcile_next_snapshot")
    conflict_reasons = {v.get("reason") for v in acct.snapshot.get("protection_conflicts", {}).values()}
    wait_for_fx = "fill_fx_unavailable" in conflict_reasons
    wait_for_contract = bool({"contract_unavailable", "fill_account_risk_unknown"} & conflict_reasons)
    if isinstance(receipt_pending, dict) and incoming["captured_at"] <= receipt_pending["at"]:
        fact = receipt_pending["order"]
        collection = "orders" if fact["status"] in {"pending", "position"} else "history"
        from .domain import order_hash

        if not any(order_hash(o) == order_hash(fact) for o in incoming[collection] if o["ticket"] == fact["ticket"]):
            incoming["reconcile_next_snapshot"] = receipt_pending
    if isinstance(receipt_pending, dict) and receipt_pending.get("protection_modify"):
        from .domain import order_hash

        fact = receipt_pending["order"]
        current = next((o for o in incoming["orders"] if o["ticket"] == fact["ticket"]), None)
        closed = any(o["ticket"] == fact["ticket"] and o.get("open_time") == fact.get("open_time")
                     and o["symbol"] == fact["symbol"] and o["status"] == "closed"
                     for o in incoming["history"])
        if (not incoming["complete"] or incoming["errors"] or not incoming["broker_online"]
                or (not closed and not current)):
            incoming["reconcile_next_snapshot"] = receipt_pending
        elif current and order_hash(current) == order_hash(fact) and receipt_pending.get("command_id"):
            cmd = db.get(m.Command, receipt_pending["command_id"])
            if cmd and cmd.account_id == acct.id and cmd.state == "succeeded":
                cmd.result = {**cmd.result, "snapshot_confirmed_at": incoming["captured_at"]}
    if (not acct.sequence or receipt_pending or (wait_for_fx and incoming.get("usd_chf_quote") != acct.snapshot.get("usd_chf_quote")) or
            (wait_for_contract and incoming["instruments"] != acct.snapshot.get("instruments")) or inventory(acct.snapshot) != inventory(incoming) or
            any(acct.snapshot.get(k) != incoming.get(k) for k in ("history", "complete", "errors", "broker_online"))):
        from .reconciliation import record_snapshot

        record_snapshot(db, acct, incoming)
    if not acct.snapshot.get("legacy_links_checked") or not acct.sequence:
        from .positions import restore_missing_legacy_links
        restore_missing_legacy_links(db,acct)
    incoming["legacy_links_checked"]=True
    from .archive import capture
    same_coverage = acct.sequence and acct.snapshot.get("archive_started") and all(
        acct.snapshot.get(k) == incoming.get(k) for k in ("complete", "broker_online", "history_truncated", "errors"))
    capture(db, acct, incoming, acct.snapshot if same_coverage else {})
    if acct.snapshot.get("retry_settlement") or not same_coverage or receipt_pending or inventory(acct.snapshot)!=inventory(incoming) or acct.snapshot.get("history")!=incoming["history"]:
        from .positions import settle_broker_exits
        settle_broker_exits(db,acct,incoming)
    incoming["archive_started"] = True if incoming["complete"] and incoming["broker_online"] else acct.snapshot.get("archive_started", False)
    incoming.setdefault("protection_conflicts", acct.snapshot.get("protection_conflicts", {}))
    from .equity import observe
    observe(db, acct, incoming)
    if receipt_pending or inventory(acct.snapshot)!=inventory(incoming):
        from ..publication_wakeup import OMS_CHANNEL, notify
        notify(db, OMS_CHANNEL, acct.id)
    acct.snapshot = incoming
    acct.sequence = snapshot.sequence
    acct.observed_at = now_ms()
    if isinstance(receipt_pending,dict) and receipt_pending.get("direct_part") and not incoming.get("reconcile_next_snapshot"):
        from .direct_parts import advance
        advance(db,acct,receipt_pending["direct_part"])
    if any(o["status"] == "pending" for o in incoming["orders"]):
        for cmd in db.scalars(select(m.Command).where(
            m.Command.account_id == acct.id, m.Command.state == "unknown"
        )):
            verify_pending_expiry(db, acct, cmd)


def receipt(db, acct, generation, body):
    return order_reports.receipt(db, acct, generation, body, clock=now_ms)


def verify_pending_expiry(db, acct, cmd):
    return order_reports.verify_pending_expiry(db, acct, cmd, clock=now_ms)


def dispatch(db, acct, generation):
    from .order_dispatch import dispatch as prepare

    return prepare(db, acct, generation, now_ms)


def expire_commands(db, acct):
    from .commands import expire_commands as expire

    expire(db, acct, now_ms())


def pending_queries(db, acct):
    """Only request original results. This path must never reconstruct an order."""
    return list(db.scalars(select(m.Command.id).where(
        m.Command.account_id == acct.id, m.Command.state == "unknown"
    )))
