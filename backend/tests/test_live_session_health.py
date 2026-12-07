import copy
import hashlib
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from alerts import live_session_health
from alerts.calendar_profile import session_from
from alerts.live_session import session_status
from alerts.market_contracts import DatasetIdentity
from alerts.storage import MarketDemand
from sqlalchemy import func, select
from test_live_session import at, generator

SCOPE = "sha256:" + hashlib.sha256(b"fixture").hexdigest()
START = datetime(2026, 12, 6, tzinfo=UTC)
END = START + timedelta(days=7)


def evidence(symbol="USD_CAD"):
    profile = generator()(SCOPE, START, END, [symbol])[symbol]
    identity = DatasetIdentity(source="oanda", channel="v20", environment="practice",
        account_scope=SCOPE, provider_symbol=symbol, basis="bid", calendar_version="fixture").model_dump()
    return identity, profile


@pytest.mark.parametrize("offset,status", [(-1, "not_yet_valid"), (0, "valid"),
    (6 * 86400000 - 1, "valid"), (6 * 86400000, "expiring"),
    (7 * 86400000 - 1, "expiring"), (7 * 86400000, "expired")])
def test_configuration_dates_are_half_open_and_default_warning_is_24h(monkeypatch, offset, status):
    monkeypatch.setattr(live_session_health.settings, "oanda_live_session_profiles", {})
    identity, profile = evidence()
    assert live_session_health.inspect(identity, profile, at=int(START.timestamp()*1000)+offset)["status"] == status


def test_identity_and_invalid_format_win_over_dates_and_boundary_is_separate(monkeypatch):
    monkeypatch.setattr(live_session_health.settings, "oanda_live_session_profiles", {})
    identity, profile = evidence()
    assert live_session_health.inspect(identity, {}, at=0)["status"] == "missing"
    assert live_session_health.inspect(identity, {"revision": "bad", "source_session": 42}, at=0)["status"] == "invalid"
    mismatched = copy.deepcopy(profile)
    mismatched["source_session"]["account_scope"] = "public"
    assert live_session_health.inspect(identity, mismatched, at=0)["status"] == "identity_mismatch"
    result = live_session_health.inspect(identity, profile, at=at("2026-12-07T21:59:00+00:00"))
    assert result["status"] == "valid" and result["market_session"] == "unknown"
    result = live_session_health.inspect(identity, profile, at=at("2026-12-07T22:00:00+00:00"))
    assert result["status"] == "valid" and result["market_session"] == "closed"
    assert "account_scope" not in result["identity"]


@pytest.mark.parametrize("start", ["2026-03-07T00:00:00+00:00", "2026-09-26T00:00:00+00:00",
                                  "2026-10-31T00:00:00+00:00"])
def test_nzd_daily_pause_uses_auckland_independently_of_new_york_dst(start):
    first = datetime.fromisoformat(start)
    profile = generator()(SCOPE, first, first+timedelta(days=7), ["NZD_USD"])["NZD_USD"]
    identity, _ = evidence("NZD_USD")
    zone = ZoneInfo("Pacific/Auckland")
    session = session_from(profile)
    assert session.timezone == "America/New_York"
    for pause in profile["closures"]:
        lower, upper = map(datetime.fromisoformat, (pause["start"], pause["end"]))
        local = lower.astimezone(zone)
        assert (local.hour, local.minute) == (7, 0)
        assert (upper-lower).total_seconds() == 240
        assert session_status(identity, profile, int(lower.timestamp()*1000))["market_session"] == "closed"


def test_summary_is_targeted_read_only_and_never_green_for_an_empty_set(database, monkeypatch):
    settings = live_session_health.settings
    monkeypatch.setattr(settings, "oanda_account_id", "fixture")
    monkeypatch.setattr(settings, "oanda_resident_symbols", "USD_CAD")
    identity, profile = evidence()
    monkeypatch.setattr(settings, "oanda_live_session_profiles", {"USD_CAD": profile, "EUR_USD": profile})
    with database.begin() as db:
        before = db.scalar(select(func.count()).select_from(MarketDemand))
        result = live_session_health.summary(db, at=int(START.timestamp()*1000))
        assert len(result["items"]) == 1
        assert result["items"][0]["dataset_id"] is None
        assert result["items"][0]["status"] == "valid"
        assert result["unused_profiles"] == ["EUR_USD"]
        assert db.scalar(select(func.count()).select_from(MarketDemand)) == before
        assert not db.new and not db.dirty and not db.deleted
    monkeypatch.setattr(settings, "oanda_resident_symbols", "")
    with database.begin() as db:
        assert live_session_health.summary(db)["items"] == []


def test_registered_live_datasets_are_deduplicated_by_full_identity(database, monkeypatch):
    from alerts.realtime_switch import preference_key
    from alerts.storage import Preference

    monkeypatch.setattr(live_session_health.settings, "oanda_account_id", "fixture")
    monkeypatch.setattr(live_session_health.settings, "oanda_resident_symbols", "")
    monkeypatch.setattr(live_session_health.settings, "oanda_live_session_profiles", {})
    identity, profile = evidence()
    from alerts.market_datasets import register_dataset

    identity["calendar_version"] = profile["revision"]
    with database.begin() as db:
        for basis in ("bid", "mid"):
            model = DatasetIdentity.model_validate({**identity, "basis": basis})
            instrument = register_dataset(db, model.model_dump(), logical_symbol="USDCAD",
                label="fixture", calendar="ny17", precision=5, volume_kind="tick_count",
                volume_unit=None, calendar_profile=profile, asset_class="forex")
            db.add(Preference(key=preference_key(instrument.id), value={"enabled": True}))
    with database.begin() as db:
        result = live_session_health.summary(db, at=int(START.timestamp()*1000))
        assert len(result["items"]) == 2
        assert all(row["status"] == "valid" for row in result["items"])
        assert not db.new and not db.dirty and not db.deleted


def test_generator_enforces_seven_actual_days_across_fall_dst():
    zone = ZoneInfo("America/New_York")
    with pytest.raises(ValueError, match="weekly"):
        generator()(SCOPE, datetime(2026, 10, 30, tzinfo=zone),
                    datetime(2026, 11, 6, tzinfo=zone), ["USD_CAD"])
