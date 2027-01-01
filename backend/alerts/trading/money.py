"""Native broker money and approved USD risk are distinct units."""

from decimal import Decimal

from ..capabilities.context import CapabilityError


def usd_rate(account, at):
    """Conservative USD cost of one account-currency unit, using executable Bid."""
    currency = account.identity.get("currency")
    if currency == "USD":
        return Decimal(1)
    if currency != "CHF":
        raise CapabilityError("CURRENCY_UNSUPPORTED", "Only USD/CHF demo accounts are supported")
    quote = account.snapshot.get("usd_chf_quote")
    if not quote or not 0 <= at - quote.get("observed_at", 0) <= 15_000:
        raise CapabilityError("FX_QUOTE_STALE", "Fresh broker USDCHF Bid/Ask required for CHF risk conversion")
    bid, ask = Decimal(quote["bid"]), Decimal(quote["ask"])
    if not 0 < bid <= ask:
        raise CapabilityError("FX_QUOTE_INVALID", "Invalid broker USDCHF Bid/Ask")
    return Decimal(1) / bid


def usd_tick_value(account, rule, at):
    """The MT4 monetary tick value stays in deposit currency for equity."""
    if rule.get("symbol") == "BTCUSD":
        size = Decimal(rule.get("usd_contract_size") or "0")
        if size <= 0:
            raise CapabilityError("INSTRUMENT_CHANGED", "Linear USD BTC contract is unavailable")
        return Decimal(rule["tick_size"]) * size
    return Decimal(rule["tick_value"]) * usd_rate(account, at)


def reserved_fee(account, order, at):
    """Preserve the approved round-trip cost through pending-to-position conversion."""
    rate = account.snapshot.get("opening_fee_rates", {}).get(order["ticket"])
    from .ticket_terms import minimum
    floor = minimum(account, order["symbol"])
    native = max(floor, Decimal(rate or 0) * Decimal(order["lots"]), -Decimal(order.get("commission") or 0))
    return native * usd_rate(account, at) if native else Decimal(0)


def frozen_exposure():
    """Additional occupied USD risk only in a virtual clock context."""
    from ..storage import _simulation_clock

    return max(Decimal(0), getattr(_simulation_clock.get(), "reserved_risk", Decimal(0)))
