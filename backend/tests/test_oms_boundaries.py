"""Contract tests that do not require an MT4 terminal or a database."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from alerts.trading.market_inputs import HistoryPolicy, MarketInputs, market_inputs
from alerts.trading.pricing import price


def test_history_policy_is_selected_by_trusted_adapter_only():
    db = SimpleNamespace(
        info={"allow_gaps": True},
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
    )
    assert market_inputs(db).policy is HistoryPolicy.ACCOUNT
    db.info["oms_market"] = MarketInputs(object(), HistoryPolicy.ESTIMATE)
    with pytest.raises(RuntimeError, match="sandbox"):
        market_inputs(db)


@pytest.mark.parametrize("up,expected", [(True, "1.09761"), (False, "1.09760")])
def test_outward_tick(up, expected):
    assert price(Decimal("1.097605"), {"tick_size": "0.00001"}, up=up) == expected
