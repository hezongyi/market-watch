from datetime import datetime

import pytest
from alerts import api
from alerts.mobile_display import MobileDisplay, delivery_message, event_time
from alerts.storage import Preference
from pydantic import ValidationError


def stamp(value):
    return int(datetime.fromisoformat(value).timestamp() * 1000)


def test_default_persistence_and_isolation(database):
    assert api.mobile_display() == {"timezone": "Asia/Shanghai"}
    with database.begin() as db:
        db.add(Preference(key="notifications", value={"timezone":"America/New_York", "quiet_start":"23:00"}))
        db.add(Preference(key="advanced_test", value={"timezone":"UTC"}))
    assert api.save_mobile_display(MobileDisplay(timezone="Europe/London")) == {"timezone":"Europe/London"}
    assert api.mobile_display()["timezone"] == "Europe/London"
    with database() as db:
        assert db.get(Preference,"notifications").value == {"timezone":"America/New_York", "quiet_start":"23:00"}
        assert db.get(Preference,"advanced_test").value == {"timezone":"UTC"}


@pytest.mark.parametrize("zone", ["unknown/zone", "../etc/passwd", "", "/etc/passwd"])
def test_invalid_zone_rejected(zone):
    with pytest.raises(ValidationError):
        MobileDisplay(timezone=zone)


def test_formatting_preserves_utc_and_date_specific_dst():
    winter, summer = stamp("2026-01-01T23:30:00+00:00"), stamp("2026-07-01T23:30:00+00:00")
    assert event_time(winter,"Asia/Shanghai") == "2026-01-02 07:30:00 UTC+08:00"
    assert event_time(winter,"America/New_York") == "2026-01-01 18:30:00 UTC-05:00"
    assert event_time(summer,"America/New_York") == "2026-07-01 19:30:00 UTC-04:00"
    original = "发生时间 自定义说明\nEURUSD\n发生时间 2026-01-01T23:30:00+00:00 / 检测延迟 1s\n信号 fixture-id"
    assert delivery_message(original,winter,"UTC") == "发生时间 自定义说明\nEURUSD\n发生时间 2026-01-01 23:30:00 UTC / 检测延迟 1s\n信号 fixture-id"
    assert original.endswith("信号 fixture-id") and "T23:30" in original


def test_http_setting_requires_session_and_csrf(database):
    from alerts.storage import LoginSession, now_ms
    from fastapi.testclient import TestClient
    client = TestClient(api.app)
    assert client.get("/api/settings/mobile-display").status_code == 401
    assert client.post("/api/settings/mobile-display", json={"timezone": "UTC"}).status_code == 401
    with database.begin() as db:
        db.add(LoginSession(token_hash=api.digest("display-fixture-session"),
            csrf="display-fixture-csrf", expires=now_ms() + 60000))
    client.cookies.set("session", "display-fixture-session")
    assert client.post("/api/settings/mobile-display", json={"timezone": "UTC"}).status_code == 403
    headers = {"x-csrf-token": "display-fixture-csrf"}
    assert client.post("/api/settings/mobile-display", json={"timezone": "invalid/zone"}, headers=headers).status_code == 422
    assert client.post("/api/settings/mobile-display", json={"timezone": "UTC"}, headers=headers).status_code == 200
    assert client.get("/api/settings/mobile-display").json() == {"timezone": "UTC"}
