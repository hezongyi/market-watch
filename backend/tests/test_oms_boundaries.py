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


def test_independent_entry_replay():
    from dataclasses import replace

    from alerts.trading.plan_engine import Decision, EntrySnapshot, Part, Target, evaluate

    target = Target(("0.01",) * 3, "1.09780", "1.10000", "1.09200")
    one = Part("pending", "0.01", "1.09780", "1.10000", "1.09200")
    empty = EntrySnapshot((), (), False, False)
    assert evaluate(empty).action == "price"
    assert evaluate(empty, target) == Decision("open", 0)
    entry = EntrySnapshot((one, one, Part("unsent")), target.amounts, False, False)
    assert evaluate(entry, target) == Decision("open", 2)
    assert evaluate(entry, replace(target, price="1.09779")) == Decision("modify", 0)
    assert evaluate(entry, replace(target, tp="1.09201")).action == "replace"
    assert evaluate(replace(entry, parts=(one,) * 3), target).action == "hold"
    for status, expected in (
        ("position", "manage"),
        ("closed", "manage"),
        ("active", "wait"),
        ("unknown", "block"),
        ("cancelled", "block"),
    ):
        facts = replace(entry, parts=(Part(status), one, Part("unsent")))
        assert evaluate(facts, target).action == expected
        assert evaluate(facts) == evaluate(facts, target)
    flat = replace(entry, parts=(Part("closed"), Part("cancelled"), Part("unsent")))
    assert evaluate(flat).action == "verify_flat"
