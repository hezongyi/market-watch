import pytest
from sqlalchemy import func, select


@pytest.mark.parametrize("stalled", ["trading_management", "mt4_continuation"])
def test_stalled_trading_role_isolated_through_maintenance(database, monkeypatch, stalled):
    from alerts import notification_runtime, storage
    from alerts import runtime_health as health

    stamp = storage.now_ms()
    monkeypatch.setattr(storage, "now_ms", lambda: stamp)
    monkeypatch.setattr(health, "now_ms", lambda: stamp)
    monkeypatch.setattr(health, "expected_roles", lambda: tuple("trading:" + r for r in health.TRADING_ROLES))
    boot = health.boot()
    reporters = {r: health.Progress("trading", r, boot) for r in health.TRADING_ROLES}
    for reporter in reporters.values():
        reporter.claim()
        reporter.record()
    with database.begin() as db:
        health.maintain(db, minutes=1, groups=["trading"])
    running = next(role for role in reporters if role != stalled)
    for delta in (16000, 45000):
        stamp += delta
        reporters[running].record()
        notification_runtime.inspect_health()
        notification_runtime.inspect_health()
        with database.begin() as db:
            bad, good = health.summary(db, [stalled, running])
            assert bad["state"] == "stale" and good["state"] == "idle"
            notes = list(db.scalars(select(storage.Notification)))
            if delta == 16000:
                assert not notes
            else:
                assert len(notes) == 1 and stalled in notes[0].payload["message"]
                assert running not in notes[0].payload["message"]
    stamp += 1000
    reporters[stalled].record()
    notification_runtime.inspect_health()
    notification_runtime.inspect_health()
    with database.begin() as db:
        notes = list(db.scalars(select(storage.Notification)))
        assert len(notes) == 2 and sum("已恢复" in n.payload["message"] for n in notes) == 1


def test_trading_health_scope(monkeypatch):
    from alerts import runtime_health as health

    monkeypatch.setattr(health.settings, "trading_runtime_enabled", True)
    assert "trading:mt4_continuation" in health.expected_roles()
    monkeypatch.setattr(health.settings, "trading_runtime_enabled", False)
    assert not any(role.startswith("trading:") for role in health.expected_roles())


def test_runtime_health_notices_are_deduplicated_and_recover(database, monkeypatch):
    from alerts import notification_runtime, runtime_health
    from alerts.storage import Notification, Outbox, Preference, now_ms

    monkeypatch.setattr(runtime_health, "MARKET_ROLES", ("chart_alert",))
    monkeypatch.setattr(runtime_health, "data_roles", lambda: ())

    notification_runtime.inspect_health()
    notification_runtime.inspect_health()
    with database.begin() as db:
        notes = list(db.scalars(select(Notification)))
        assert len(notes) == 1
        assert notes[0].kind == "system"
        assert "chart_alert" in notes[0].payload["message"]
        assert db.scalar(select(func.count()).select_from(Outbox)) == 1

        db.add(Preference(key=runtime_health.key("chart_alert"), value={
            "checked_at": now_ms(), "stale_after_ms": 15000, "error_type": None,
        }))

    notification_runtime.inspect_health()
    notification_runtime.inspect_health()
    with database.begin() as db:
        notes = list(db.scalars(select(Notification).order_by(Notification.created_at)))
        assert len(notes) == 2
        assert notes[1].kind == "system"
        assert "已恢复" in notes[1].payload["message"]
        assert db.scalar(select(func.count()).select_from(Outbox)) == 2


def test_notification_profile_owns_projection_retention_and_delivery_loops():
    from alerts.notification_runtime import build_loops

    roles = [loop.role for loop in build_loops()]
    assert roles == [
        "briefing_generation", "notification_projection", "notification_retention", "notification_delivery",
    ]


def test_missing_runtime_roles_wait_for_startup_grace(database, monkeypatch):
    from alerts import notification_runtime, runtime_health
    from alerts.storage import Notification
    from sqlalchemy import select

    monkeypatch.setattr(runtime_health, "MARKET_ROLES", ("chart_alert",))
    monkeypatch.setattr(runtime_health, "data_roles", lambda: ())
    notification_runtime.inspect_health(startup_grace_until=10**15)
    with database.begin() as db:
        assert db.scalar(select(Notification)) is None


def test_notification_worker_roles_are_in_health_scope(database, monkeypatch):
    from alerts import notification_runtime, runtime_health
    from alerts.storage import Notification, Preference, now_ms
    from sqlalchemy import select

    monkeypatch.setattr(runtime_health, "MARKET_ROLES", ())
    monkeypatch.setattr(runtime_health, "data_roles", lambda: ())
    with database.begin() as db:
        db.add(Preference(key=runtime_health.key("notification_delivery"), value={
            "state": "idle", "checked_at": now_ms(), "stale_after_ms": 15000,
            "error_type": "RuntimeError",
        }))
    notification_runtime.inspect_health()
    with database.begin() as db:
        assert "notification_delivery" in db.scalar(select(Notification)).payload["message"]
