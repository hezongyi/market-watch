from decimal import Decimal
from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading.entry_signal import capture_levels, confirmed, freeze, market_terms, threshold

RULE = {"tick_size": "0.00001"}
BAR = dict(start=100, end=200, complete=True, source_confirmed=True, high="1.07800", low="1.07500", close="1.07420")


def test_capture_offsets_mirror_and_round_outward():
    sell = capture_levels(BAR, "0.002", "sell", RULE)
    buy = capture_levels(BAR, "0.002", "buy", RULE)
    assert Decimal(sell["entry"]) == Decimal(buy["initial_sl"]) == Decimal("1.07440")
    assert Decimal(sell["initial_sl"]) == Decimal(buy["entry"]) == Decimal("1.07860")
    assert threshold("1.075", "above", RULE, atr="0.00201", multiplier="0.3") == "1.07561"
    assert threshold("1.075", "below", RULE, atr="0.00201", multiplier="0.3") == "1.07439"


def test_strict_levels_and_relative_cross():
    assert not confirmed("1", "1", "above")
    assert not confirmed("1", "1", "below")
    assert confirmed("1.01", "1", "above")
    assert confirmed("1.01", "1", "above", previous="1.02", prior_level="1.02")
    assert not confirmed("1.01", "1", "above", previous="1.02", prior_level="1.01")


def test_deadlines_and_chase():
    def signal(started, cutoff):
        return freeze(BAR, "1.07440", "below", "0.002", started=started, cutoff=cutoff, window_ms=300000)

    assert not signal(200, 201)
    assert not signal(199, 200)
    assert signal(199, 201)["execution_deadline"] == 201
    frozen = signal(199, 400000)
    assert frozen["execution_deadline"] == 300200
    intent = SimpleNamespace(order_type="sell", max_deviation="0.00020")
    def terms(bid, at):
        return market_terms(frozen, {"bid": bid}, RULE, intent, "0.3", at)
    assert terms("1.07400", 200)["max_deviation"] == "0.00020"
    assert terms("1.07370", 300199)["max_deviation"] == "0.00010"
    with pytest.raises(CapabilityError):
        terms("1.07350", 201)
    with pytest.raises(CapabilityError):
        terms("1.07400", 300200)
