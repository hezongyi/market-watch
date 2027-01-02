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


def test_wire_command_requires_matching_dispatched_generation():
    from alerts.capabilities.context import CapabilityError
    from alerts.trading.broker_contract import command_frame

    acct = SimpleNamespace(id="isolated", generation=2, identity=dict(environment="demo"))
    cmd = SimpleNamespace(
        id="c",
        account_id=acct.id,
        request_id="r",
        generation=2,
        state="dispatched",
        expires_at=100,
        payload={"action": "cancel", "ticket": "1"},
    )
    assert command_frame(acct, cmd, 2, "100", None)["command_id"] == "c"
    for field, value in (
        ("account_id", "elsewhere"),
        ("generation", 1),
        ("state", "accepted"),
        ("state", "unknown"),
    ):
        invalid = SimpleNamespace(**{**vars(cmd), field: value})
        with pytest.raises(CapabilityError, match="not dispatched"):
            command_frame(acct, invalid, 2, "100", None)
    with pytest.raises(CapabilityError, match="superseded"):
        command_frame(acct, cmd, 1, "100", None)
