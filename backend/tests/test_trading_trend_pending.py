"""Rolling trend entries must not inherit close-market or capture semantics."""

from decimal import Decimal

import pytest
from alerts.trading import (
    entry_preparation,
    entry_signal,
    inputs,
    managed_exit,
    references,
    templates,
)
from alerts.trading.schemas import PlanSpec
from pydantic import ValidationError
from test_trading_entry_modes import pending_spec


def rolling_spec(kind="sell_stop", **policy):
    body = pending_spec()
    first = body["steps"][0]
    first["intent"].update(order_type=kind)
    if kind.startswith("buy"):
        first["intent"].update(sl="1.06000", tp="1.12000")
    first["condition"] = dict(
        kind="price_signal", source="price_signal_v1",
        signal=dict(
            direction="above" if kind in ("buy_stop", "sell_limit") else "below",
            basis="trend", timeframe="H4", composite_id="test", revision_id="rev", calendar="ny17",
            multiplier="0.3", points=[dict(start=1, field="price", price="1.07000"),
                                      dict(start=5, field="price", price="1.06800")],
            trend_pending_v1={"missed": "wait", **policy},
        ),
    )
    return body


@pytest.mark.parametrize("kind,expected", [
    ("buy_limit", "1.06690"), ("sell_stop", "1.06690"),
    ("sell_limit", "1.06810"), ("buy_stop", "1.06810"),
])
def test_rolling_projection(monkeypatch, kind, expected):
    spec = PlanSpec.model_validate(rolling_spec(kind))
    assert entry_preparation.rule_format(spec) == 11
    step = spec.steps[0]
    source = step.condition.signal
    bars = [dict(start=i, end=i+1, high="1.08", low="1.06", close="1.07",
                 source_confirmed=True, complete=True) for i in range(1, 6)]
    monkeypatch.setattr(managed_exit, "check_latest_period", lambda *_: None)
    monkeypatch.setattr(inputs, "candle_capture_bar", lambda *a, **kw: dict(bar=bars[-1], atr="0.002"))
    rule = {"tick_size": "0.00001"}
    result = entry_signal.rolling_target(None, source, bars, 6, rule)
    assert Decimal(result["price"]) == Decimal(expected)
    assert Decimal(result["line"]) == Decimal("1.06750")
    assert entry_signal.next_close(None, step, 6, 100) is None
    assert "滚动挂单" in entry_signal.summary(spec.model_dump())["text"]
    assert Decimal(entry_signal.rolling_target(None, source.model_copy(update={"multiplier": None}),
                                       bars, 6, rule)["offset"]) == 0


def test_invalid_rolling_combinations():
    for kind, policy in [("sell", {}), ("buy_limit", dict(missed="chase", max_chase_r="0.2", window_minutes=5)),
                         ("buy_stop", dict(missed="chase")), ("sell_stop", dict(window_minutes=5))]:
        with pytest.raises(ValidationError):
            PlanSpec.model_validate(rolling_spec(kind, **policy))
    for update in [dict(direction="above"), dict(trend_pending_v1=None), dict(max_chase_atr="2"),
                   dict(trend_pending_v1=dict(missed="wait", invalidation=dict(
                       price="1.12", direction="above", confirmation="close")))]:
        body = rolling_spec()
        body["steps"][0]["condition"]["signal"].update(update)
        with pytest.raises(ValidationError):
            PlanSpec.model_validate(body)


def test_rolling_template_and_independent_invalidation():
    body = rolling_spec(missed="chase", max_chase_r="0.2", window_minutes=5,
                        invalidation=dict(price="1.12000", direction="above", confirmation="close", timeframe="D1"))
    spec = PlanSpec.model_validate(body)
    assert {b["timeframe"] for b in references.bindings(spec.model_dump())} == {"H4", "D1"}
    recipe = templates.recipe(spec, [])
    shape = recipe["steps"][0]["condition"]["entry_shape"]
    assert shape["trend_pending_v1"] == {"missed": "wait"}
    templates.verify_instance(recipe, spec.steps)


@pytest.mark.parametrize("kind,risk", [("sell_stop", "5.16"), ("sell", "5.56")])
def test_rolling_budget(kind, risk):
    from types import SimpleNamespace

    from alerts.capabilities.context import CapabilityError
    from alerts.trading.order_target import budget_entry
    from test_trading_commands import snapshot

    body = rolling_spec()
    body["max_account_risk_usd"] = "50"
    body["steps"][0]["intent"].update(sizing="risk_budget_usd_v1", lots="1", max_loss_usd="15",
                                     max_deviation="0.00020", price="1.06583", sl="1.06833", tp="1.04")
    spec = PlanSpec.model_validate(body)
    step = spec.steps[0]
    snap = snapshot().model_dump()
    snap["history"] = [dict(symbol="EURUSD", status="closed", commission="-8", lots="1")]
    snap["orders"] = [dict(symbol="EURUSD", ticket=1, order_type="buy", open_price="1.10",
                           sl="1.05624", lots="0.01")]
    acct = SimpleNamespace(snapshot=snap, identity=snap["identity"])
    payload = dict(step.intent.model_dump(), order_type=kind)
    result = budget_entry(acct, spec, step, payload, snap["captured_at"])
    assert Decimal(result["worst_risk"]) == Decimal(risk)
    assert Decimal(result["available"]) == Decimal("6.24")
    assert result["limiting_factor"] == "account"
    with pytest.raises(CapabilityError, match="止盈"):
        budget_entry(acct, spec, step, dict(payload, tp="1.07"), snap["captured_at"])
