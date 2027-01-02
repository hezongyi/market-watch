"""Only an account-bound calendar may identify a planned market closure."""

from ..calendar_profile import closures_from
from ..capabilities.context import CapabilityError
from ..domain import calendar_from, scheduled_open
from ..storage import Instrument, MarketDataset, RealtimeMapping, instant
from .candle_quality import verify_session_identity
from .domain import FRESH_MS, fail


def closed(db, acct, step, at):
    from ..market_contracts import DatasetIdentity
    from .market_binding import belongs, selected

    symbol = step.intent.symbol
    from .broker_sessions import status
    from .session_exceptions import closure
    current = status(acct, symbol, at)
    if (current and current["phase"] == "closed") or closure(db, acct, symbol, at):
        return True
    binding = step.condition.signal or step.condition.capture
    if binding:
        from ..storage import CompositeRevision

        rev = db.get(CompositeRevision, binding.revision_id)
        if not rev or rev.mapping_id != binding.mapping_id:
            return False
        mapping = db.get(RealtimeMapping, rev.mapping_id)
        target = db.get(MarketDataset, mapping.target_dataset_id) if mapping else None
        if not target or target.identity["source"] != "mt4":
            return False
        if not belongs(acct.id, acct.identity, symbol, DatasetIdentity.model_validate(target.identity)):
            return False
    else:
        pair = selected(db, acct, symbol, ready=False)
        if not pair:
            return False
        rev, target = pair
    inst = db.get(Instrument, target.instrument_id)
    profile = inst.calendar_profile if inst else None
    if not profile or profile.get("revision") != target.identity.get("calendar_version"):
        return False
    if "shadow" in profile["revision"].lower():
        return False
    try:
        verify_session_identity(profile, target.identity)
        calendar = calendar_from(rev.rules["aggregation_calendar"], profile, explicit=True)
        return not scheduled_open(instant(at - at % 60000), calendar, closures=closures_from(profile))
    except (ValueError, CapabilityError):
        return False


def check_pending_window(identity, payload, at, *, code="PENDING_WINDOW_SHORT"):
    # Dukascopy MT4 Demo rejected expirations below ten minutes (error 3).
    # Never extend the approved window or substitute a market order.
    if (
        payload.get("action") == "open"
        and payload.get("pending_until")
        and identity["environment"] == "demo"
        and "dukascopy" in identity["broker"].lower()
    ):
        cutoff = payload["pending_until"] - 600_000
        if at >= cutoff:
            fail(code, "模拟挂单按整分钟到期，首次挂单或重挂时须剩余超过十分钟")
        return cutoff
    return None


def require_pending(db, acct, step, at, *, gtc=False):
    """An expired price needs re-observation. Never downgrade to GTC."""
    kind = step.intent.order_type
    capability = "pending_expiry_v1" if kind == "sell_stop" else "split_pending_expiry_v1"
    if gtc:
        from .touch import require_gtc
        require_gtc(acct)
    elif not acct.snapshot.get(capability) or not acct.snapshot.get("pending_expiry_receipt_v1"):
        fail("PENDING_EXPIRY_UNVERIFIED", "等待 MT4 确认原生挂单到期能力")
    if closed(db, acct, step, at):
        fail("MARKET_CLOSED", "等待开市")
    from .broker_sessions import status
    session = status(acct, step.intent.symbol, at)
    if session and session["phase"] != "open":
        fail("QUOTE_STALE", "等待交易时段内两次新报价")
    quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        fail("QUOTE_STALE", "等待有效交易报价")


def market_wait(db, acct, step, at):
    """Explain a review snapshot only. Do not authorize or consume an entry."""
    from decimal import Decimal

    if closed(db, acct, step, at):
        return "MARKET_CLOSED"
    quote = acct.snapshot.get("quotes", {}).get(step.intent.symbol)
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        return "QUOTE_STALE"
    if Decimal(quote["ask"]) - Decimal(quote["bid"]) > Decimal(step.intent.max_spread):
        return "SPREAD_LIMIT"
    return None


def management_wait(acct, step, at):
    """Keep conditional exits armed while the broker explicitly blocks trading."""
    from .broker_sessions import status
    from .order_target import contract
    from .watch_policy import workflow_allowed
    if not workflow_allowed(acct, True) or step.module not in {"protection", "exit"}:
        return False
    symbol = step.intent.symbol
    session = status(acct, symbol, at)
    return (bool(session and session["phase"] == "closed")
            or not contract(acct, step.intent).get("trade_allowed"))
