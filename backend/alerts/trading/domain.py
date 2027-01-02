"""Deterministic checks; terminal checks remain authoritative at execution time."""

import hashlib
import json
from decimal import Decimal

from ..capabilities.context import CapabilityError
from .money import usd_tick_value
from .schemas import Action

D = Decimal
FRESH_MS = 15_000
ACTIVE = {"accepted", "dispatched", "executing", "unknown"}
TERMINAL = {"succeeded", "rejected", "expired"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def fail(code, message):
    raise CapabilityError(code, message)


def order_hash(row, *, legacy=False):
    # Floating P&L and observation time must not invalidate a ticket edit.
    fields = {k: row[k] for k in ("ticket", "symbol", "order_type", "lots", "open_price", "sl", "tp", "status")}
    if not legacy:
        fields["opened"] = row.get("open_time") or row["broker_time"]
    return digest(fields)


def verified_stop(cmd):
    """A confirmed stop edit, never an acceptance or a different broker order."""
    result = cmd.result or {}
    order = result.get("order") or {}
    return (cmd.state == "succeeded" and cmd.payload.get("action") == "modify"
            and result.get("broker_verified") is True and order.get("status") == "position"
            and order.get("ticket") and order["ticket"] == cmd.payload.get("ticket")
            and D(order.get("sl") or 0) == D(cmd.payload.get("sl") or 0) > 0)


def blockers(account, at):
    snapshot = account.snapshot
    result = []
    if not account.enabled:
        result.append("ACCOUNT_DISABLED")
    if account.identity.get("environment") not in {"live", "demo"}:
        result.append("DEMO_ONLY")
    if not account.observed_at or not 0 <= at - account.observed_at <= FRESH_MS:
        result.append("BRIDGE_OFFLINE")
    if not snapshot or not 0 <= at - snapshot.get("captured_at", 0) <= FRESH_MS:
        result.append("SNAPSHOT_STALE")
    for key in ("ea_online", "broker_online", "trading_allowed", "complete"):
        if not snapshot.get(key):
            result.append(key.upper())
    if snapshot.get("errors"):
        result.append("SNAPSHOT_ERRORS")
    return result


def check_order_grid(payload, rule):
    tick = D(rule["tick_size"])
    for key in ("price", "sl", "tp"):
        value = payload.get(key)
        if key in payload and value is None:
            fail("INVALID_ARGUMENT", "Omit protection to preserve it; use decimal 0 to clear it")
        if value is not None and (D(value) < 0 or D(value) % tick):
            fail("PRICE_STEP", f"{key} violates tick size")
    if payload.get("lots") is not None:
        lots = D(payload["lots"])
        if not D(rule["lot_min"]) <= lots <= D(rule["lot_max"]) or lots % D(rule["lot_step"]):
            fail("LOT_STEP", "Quantity violates broker minimum/maximum/step")


def check_intent(account, payload, at, *, risk_limit, preview_only=False):
    intent = Action.model_validate(payload)
    blocked = blockers(account, at)
    if preview_only:
        blocked = [b for b in blocked if b not in {"ACCOUNT_DISABLED", "TRADING_ALLOWED"}]
    if intent.protection_policy == "explicit_clear_sl_demo_v1" or (intent.action == "modify" and intent.sl is not None and D(intent.sl) <= 0):
        fail("STOP_REQUIRED", "必须保留有效止损")
    if blocked:
        fail("NOT_READY", ", ".join(blocked))
    snap = account.snapshot
    from .supervision import adds_risk
    if not preview_only and adds_risk(payload) and intent.symbol in snap.get("broker_halts",{}):
        fail("MARKET_CLOSED","券商已返回休市，等待该品种确认恢复交易")
    if adds_risk(payload) and snap.get("reconcile_next_snapshot"):
        fail("DEPENDENCY_PENDING", "Waiting for a broker capture after the previous receipt")
    if adds_risk(payload) and snap.get("protection_conflicts"):
        fail("PROTECTION_CHANGED", "Broker protection differs from confirmed protection; new entries paused")
    rule = next((r for r in snap["instruments"] if r["symbol"] == intent.symbol), None)
    quote = snap["quotes"].get(intent.symbol)
    if not rule or not rule["trade_allowed"] or rule["version"] != intent.rule_version:
        fail("INSTRUMENT_CHANGED", "Exact symbol and approved contract version required")
    ticket = next((o for o in snap["orders"] if o["ticket"] == intent.ticket), None)
    if intent.action != "open":
        if not ticket or order_hash(ticket) != intent.expected_order_hash:
            fail("TICKET_CONFLICT", "Ticket changed or is missing; review current broker facts")
        if intent.gtc and (ticket["status"] != "pending" or not ticket.get("gtc") or ticket.get("expiration")):
            fail("TICKET_CONFLICT", "长期挂单状态已变化")
        if intent.expected_expiration is not None and (
                ticket["status"] != "pending" or ticket.get("expiration") != intent.expected_expiration):
            fail("TICKET_CONFLICT", "原票到期时间已变化")
        if ticket["symbol"] != intent.symbol:
            fail("TICKET_CONFLICT", "Ticket belongs to a different symbol")
        if intent.action == "close" and ticket["status"] != "position":
            fail("TICKET_CONFLICT", "Only positions can be closed")
        if intent.action == "cancel" and ticket["status"] != "pending":
            fail("TICKET_CONFLICT", "Only pending orders can be cancelled")
    tick = D(rule["tick_size"])
    check_order_grid(payload, rule)
    if intent.action == "cancel":
        return {"symbol": intent.symbol, "quote": quote, "rule_version": rule["version"],
                "terminal_check_required": True, "account_risk_unknown": False}
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE", "Fresh execution Bid/Ask required")
    bid, ask = D(quote["bid"]), D(quote["ask"])
    if ask - bid > D(intent.max_spread):
        fail("SPREAD_LIMIT", "Spread exceeds the approved limit")
    if intent.action == "close":
        lots = D(intent.lots)
        left = D(ticket["lots"]) - lots
        if left < 0 or (left and (left < D(rule["lot_min"]) or left % D(rule["lot_step"]))):
            fail("LOT_REMAINDER", "Close would leave an invalid quantity")
    order_type = intent.order_type if intent.action == "open" else ticket["order_type"]
    buy = order_type.startswith("buy")
    market = ask if buy else bid
    price = D(intent.price) if intent.price is not None else D(ticket["open_price"])
    reference = ((bid if buy else ask) if intent.action == "modify" else market) if order_type in {"buy", "sell"} else price
    distance = max(D(rule["stop_distance"]), D(rule["freeze_distance"]))
    tp_only = (intent.action == "modify" and intent.price is None and intent.sl is None
               and intent.tp is not None and D(ticket["sl"]) > 0)
    tighten_only = (intent.action == "modify" and intent.price is None and intent.tp is None
                    and intent.sl is not None and D(ticket["sl"]) > 0
                    and (D(intent.sl)-D(ticket["sl"])) * (1 if buy else -1) > 0)
    if intent.action in {"open", "modify"} and not tp_only:
        tick_usd = usd_tick_value(account, rule, at)
        if intent.action == "modify":
            effective_sl = D(payload.get("sl", ticket["sl"]))
            entry = price if ticket["status"] == "pending" else D(ticket["open_price"])
            loss = max(D(0), (entry - effective_sl) * (1 if buy else -1)) / tick * tick_usd * D(ticket["lots"])
            if effective_sl and not tighten_only and (loss > D(intent.max_loss_usd) or loss > D(risk_limit)):
                fail("RISK_LIMIT", "Modified protection exceeds approved USD budget")
    if intent.gtc and intent.action=="modify":
        side = 1 if order_type in {"buy_stop","sell_limit"} else -1
        if side*(D(ticket["open_price"])-market)<=D(rule["freeze_distance"]) or side*(price-market)<=distance:
            fail("PENDING_DISTANCE","挂单进入冻结距离，暂不能改价")
    if intent.action == "open":
        if order_type in {"buy", "sell"} and abs(price - market) > D(intent.max_deviation):
            fail("DEVIATION_LIMIT", "Execution quote moved beyond approved deviation")
        if order_type in {"buy_limit", "sell_stop"} and (market <= price or market - price < distance):
            fail("PENDING_DISTANCE", "Pending price is too high/close")
        if order_type in {"buy_stop", "sell_limit"} and (price <= market or price - market < distance):
            fail("PENDING_DISTANCE", "Pending price is too low/close")
    if intent.action in {"open", "modify"}:
        if intent.action == "modify" and D(payload.get("sl", ticket["sl"])) <= 0:
            fail("STOP_REQUIRED", "必须保留有效止损")
        for key in ("sl", "tp"):
            raw = payload.get(key, ticket[key] if ticket else "0")
            value = D(raw)
            if value:
                gap = (reference - value) if (key == "sl") == buy else (value - reference)
                if gap <= 0 or gap < distance:
                    fail("PROTECTION_DISTANCE", f"{key} is on the wrong side or too close")
    if intent.action == "open":
        loss = abs(reference - D(intent.sl)) / tick * tick_usd * D(intent.lots)
        if loss > D(intent.max_loss_usd) or loss > D(risk_limit):
            fail("RISK_LIMIT", "Initial risk exceeds approved USD budget")
        if D(rule["margin_per_lot"]) * D(intent.lots) > D(snap["free_margin"]):
            fail("MARGIN_LIMIT", "Insufficient observed free margin")
    if intent.action in {"open", "modify"} and not tp_only:
        from .equity import check_change
        check_change(account, intent, ticket, reference, rule, at)
        repair = (intent.action == "modify" and intent.price is None and intent.sl is not None and
                  (D(ticket["sl"]) <= 0 or (D(intent.sl) - D(ticket["sl"])) * (1 if buy else -1) > 0))
        from .money import frozen_exposure
        total = loss + frozen_exposure()
        for row in snap["orders"]:
            if ticket and row["ticket"] == ticket["ticket"]:
                continue
            contract = next((r for r in snap["instruments"] if r["symbol"] == row["symbol"]), None)
            contract = contract or row.get("valuation")
            if not contract or D(contract["tick_size"]) <= 0 or D(contract["tick_value"]) <= 0 or D(row["sl"]) <= 0:
                if repair:
                    continue
                fail("ACCOUNT_RISK_UNKNOWN", "All active account exposure needs known protection/rules")
            from .money import reserved_fee
            total += reserved_fee(account,row,at)
            total += (max(D(0), (D(row["open_price"]) - D(row["sl"])) * (1 if row["order_type"].startswith("buy") else -1)) /
                      D(contract["tick_size"]) * usd_tick_value(account, contract, at) * D(row["lots"]))
        if not tighten_only and total > D(risk_limit):
            fail("ACCOUNT_RISK_LIMIT", "Cumulative protected exposure exceeds approved account limit")
    return {"symbol": intent.symbol, "quote": quote, "rule_version": rule["version"],
            "terminal_check_required": True, "account_risk_unknown": False}
