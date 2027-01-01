"""Native expiry and GTC are independent authorizations on the same bridge."""

from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.config import settings
from alerts.trading import pending_capabilities as caps
from alerts.trading.schemas import PlanSpec
from test_trading_commands import snapshot
from test_trading_trend_pending import rolling_spec


@pytest.fixture
def account(monkeypatch):
    snap = snapshot().model_dump()
    snap.update(gateway_workflow=13, pending_gtc_v1=True, file_pending_gtc_v1=True)
    acct = SimpleNamespace(
        id="test",
        sequence=1,
        generation=1,
        enabled=True,
        snapshot=snap,
        identity=snap["identity"],
        observed_at=snap["captured_at"],
    )
    monkeypatch.setattr(settings, "oms_trend_pending_accounts", frozenset({acct.id}))
    monkeypatch.setattr(settings, "oms_touch_accounts", frozenset({acct.id}))
    return acct


@pytest.mark.parametrize("gateway", [11, 12, 13])
def test_legacy_deadline_compatibility_and_gtc_gateway(account, gateway):
    account.snapshot["gateway_workflow"] = gateway
    report = caps.report(account, account.observed_at)
    assert report["admitted"] and report["symbols"]["EURUSD"]["can_submit"]
    assert report["symbols"]["EURUSD"]["gtc"]["can_submit"] == (gateway >= 12)
    assert bool(report["gtc"]["reason"]) == (gateway == 11)
    caps.require_admission(account, PlanSpec.model_validate(rolling_spec()).steps[0])


@pytest.mark.parametrize("kind", caps.KINDS)
def test_gtc_does_not_require_native_deadline(account, kind):
    account.snapshot.update(
        pending_expiry_v1=False, split_pending_expiry_v1=False, pending_expiry_receipt_v1=False
    )
    report = caps.report(account, account.observed_at)
    symbol = report["symbols"]["EURUSD"]
    assert report["missing"][kind] and not report["gtc"]["missing"]
    assert not symbol["can_submit"] and not symbol["can_chase"] and not symbol["kinds"]
    assert symbol["gtc"]["can_submit"] and symbol["gtc"]["rolling"]
    assert kind in symbol["gtc"]["kinds"]
    step = PlanSpec.model_validate(rolling_spec(kind)).steps[0]
    caps.require_admission(account, step, gtc=True)
    caps.require_current(account, kind, account.observed_at, gtc=True)
    with pytest.raises(CapabilityError):
        caps.require_current(account, kind, account.observed_at)


@pytest.mark.parametrize("flag", ["pending_gtc_v1", "file_pending_gtc_v1"])
def test_expiry_support_cannot_substitute_for_gtc(account, flag):
    account.snapshot[flag] = False
    report = caps.report(account, account.observed_at)
    symbol = report["symbols"]["EURUSD"]
    assert report["gtc"]["missing"] == [flag]
    assert symbol["can_submit"] and not symbol["gtc"]["can_submit"]
    assert not symbol["gtc"]["rolling"] and not symbol["gtc"]["kinds"]
    with pytest.raises(CapabilityError, match="长期挂单"):
        caps.require_admission(account, PlanSpec.model_validate(rolling_spec()).steps[0], gtc=True)
    with pytest.raises(CapabilityError, match="长期挂单"):
        caps.require_current(account, "sell_stop", account.observed_at, gtc=True)


def test_gtc_fixed_source_permission_and_snapshot_are_distinct(account):
    symbol = caps.report(account, account.observed_at, {})["symbols"]["EURUSD"]["gtc"]
    assert symbol["can_submit"] and not symbol["rolling"]
    account.snapshot["trading_allowed"] = False
    symbol = caps.report(account, account.observed_at)["symbols"]["EURUSD"]["gtc"]
    assert symbol["kinds"] and not symbol["can_submit"]
    account.sequence = 0
    report = caps.report(account, account.observed_at)
    assert not report["current"] and report["gtc"]["missing"] == ["CURRENT_SNAPSHOT_REQUIRED"]
    assert not report["symbols"]["EURUSD"]["gtc"]["kinds"]
