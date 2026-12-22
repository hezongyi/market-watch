from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import bridge, management, market_basis, service
from alerts.trading.protection import activation, reference, stop_price
from alerts.trading.schemas import StopProtection
from test_trading_managed_exit import action, install, position, quote

pytest_plugins = ("test_trading_commands",)

RULE = dict(tick_size="0.00001", tick_value="1")
SHORT = dict(order_type="sell", open_price="1.10000", sl="1.10300", lots="0.30")


@pytest.mark.parametrize("sign", [-1, 1])
def test_targets(sign):
    anchor = dict(SHORT, order_type="buy" if sign == 1 else "sell", sl=str(Decimal("1.1")-sign*Decimal(".003")))
    policy = StopProtection(mode="lock", start="r", lock_r="0.5")
    key = "bid" if sign == 1 else "ask"
    assert activation(policy, anchor, {"observed_at": 1, key: str(Decimal("1.1")+sign*Decimal(".006"))}, "2")
    assert stop_price(policy, anchor, anchor, RULE) == Decimal("1.1")+sign*Decimal(".0015")
    with pytest.raises(CapabilityError):
        activation(policy, anchor, {}, "2")
    cost = StopProtection(mode="cost", start="r")
    with pytest.raises(CapabilityError):
        stop_price(cost, anchor, anchor, RULE)
    assert stop_price(cost, anchor, dict(anchor, commission="-1", swap="0.01"), RULE) == (
        Decimal("1.1")+sign*Decimal(".00004"))


@pytest.mark.parametrize("offset", range(4))
def test_reference(monkeypatch, offset):
    from alerts.trading import managed_exit
    bars = [dict(start=i, end=i+1, high=str(i+2), low=str(i+1), complete=True, source_confirmed=True)
            for i in range(4)]
    monkeypatch.setattr(managed_exit, "latest_complete_bar", lambda *args: bars[-1])
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda db, source, a, b: [(i,i+1) for i in range(a,b)])
    bar, _ = reference(None, None, bars, offset, 4)
    policy = StopProtection(mode="candle", offset=offset, atr="0.3")
    assert stop_price(policy, SHORT, SHORT, RULE, bar=bar, atr="0.00101") == Decimal(5-offset)+Decimal(".00031")
    bars[-1-offset]["complete"] = False
    with pytest.raises(CapabilityError):
        reference(None, None, bars, offset, 4)


@pytest.mark.parametrize(("policy","expected"), [
    (dict(mode="lock", start="r", lock_r="0.5"), "1.09850"),
    (dict(mode="distance", start="r", distance="0.00200"), "1.09600")])
def test_dispatch(database, account_id, monkeypatch, policy, expected):
    from alerts import history_retention
    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    steps = [dict(id="protect", module="protection",
                  condition=dict(kind="protection_v1", source="managed_exit_v1", threshold="2",
                                 managed_exit=dict(protection=policy)),
                  intent=action("p0", action="modify", sl_policy="confirmed_trail_v1"))]
    with database.begin() as db:
        acct = service.account(db, account_id)
        install(db, acct, [position("10", "0.30", tp="1.04000")], steps)
        quote(acct, "1.09400")
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        assert Decimal(frame["payload"]["sl"]) == Decimal(expected)
        assert not bridge.dispatch(db, acct, 1)
