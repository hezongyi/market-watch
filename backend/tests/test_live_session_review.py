"""Calendar notices use the real runtime scan and are retired before stale delivery."""

from datetime import UTC, datetime, timedelta

import httpx
from alerts import live_session_review as review
from alerts import notification_policy, notification_runtime, notify, runtime_health, storage
from alerts.config import settings
from alerts.storage import Notification, Outbox
from sqlalchemy import select
from test_live_session import generator
from test_trading_postgres import pg as pg


def setup(monkeypatch, *, end=None):
    monkeypatch.setattr(settings, "oanda_account_id", "review-test-account")
    end = end or datetime(2026, 12, 14, tzinfo=UTC)
    profiles = generator()(review.account_scope(), end - timedelta(days=7), end, list(review.SYMBOLS))
    monkeypatch.setattr(settings, "oanda_live_session_profiles", profiles)
    return profiles, int(end.timestamp() * 1000)


def test_runtime_groups_three_symbols_and_notifies_once_per_stage(database, monkeypatch):
    profiles, end = setup(monkeypatch)
    clock = [end - review.LEAD_MS - 1]
    monkeypatch.setattr("alerts.storage.now_ms", lambda: clock[0])
    monkeypatch.setattr(runtime_health, "expected_roles", lambda: ())
    monkeypatch.setattr(runtime_health, "restarts", lambda *a, **kw: ())
    notification_runtime.inspect_health()
    with database() as db:
        assert db.scalar(select(Notification)) is None
    for stamp in [end - review.LEAD_MS, end - 1, end, end + 1]:
        clock[0] = stamp
        notification_runtime.inspect_health()
    with database() as db:
        notes = list(db.scalars(select(Notification).order_by(Notification.created_at)))
        assert len(notes) == 2
        assert [n.payload["context"]["session_review"]["stage"] for n in notes] == ["expiring", "expired"]
        assert notes[0].status == "resolved" and notes[0].ack_at is None
        assert notes[1].payload["context"]["session_review"]["symbols"] == sorted(review.SYMBOLS)
        assert review.account_scope() not in str([n.payload for n in notes])
        assert "2026-12-14 08:00" in notes[1].payload["message"]
        assert {r.status for r in db.scalars(select(Outbox))} == {"cancelled", "pending"}
        assert settings.oanda_live_session_profiles == profiles


def test_renewal_suppresses_old_notice_before_delivery_and_preserves_ack(database, monkeypatch):
    _, end = setup(monkeypatch)
    with database.begin() as db:
        review.inspect(db, at=end - 1)
        old = db.scalar(select(Notification))
        assert not notification_policy.obsolete_system_notice(db, old, at=end - 1)
        ident = old.id
    setup(monkeypatch, end=datetime(2026, 12, 21, tzinfo=UTC))
    with database.begin() as db:
        old = db.get(Notification, ident)
        assert notification_policy.obsolete_system_notice(db, old, at=end - 1)
        review.inspect(db, at=end - 1)
        assert old.status == "resolved" and old.ack_at is None
        assert db.scalar(select(Outbox)).status == "cancelled"
        assert len(list(db.scalars(select(Notification)))) == 1


def test_other_accounts_products_and_channels_do_not_create_calendar_notices(database, monkeypatch):
    profiles, end = setup(monkeypatch)
    profiles["EUR_USD"]["source_session"]["account_scope"] = "sha256:" + "0" * 64
    profiles["USD_CAD"]["source_session"]["provider_symbol"] = "NZD_USD"
    profiles["XAU_USD"]["source_session"]["channel"] = "other"
    with database.begin() as db:
        assert review.inspect(db, at=end) == []
        assert db.scalar(select(Notification)) is None
        assert db.scalar(select(Outbox)) is None


def test_postgres_delivery_rechecks_renewal_before_runtime_scan(pg, monkeypatch):
    engine, factory = pg
    storage.Base.metadata.create_all(engine)
    monkeypatch.setattr(storage, "Session", factory)
    _, end = setup(monkeypatch)
    clock = [end - 12 * 3600_000]
    monkeypatch.setattr(notify, "now_ms", lambda: clock[0])
    monkeypatch.setattr(settings, "delivery_enabled", True)
    monkeypatch.setattr(settings, "ntfy_topic", "test-only-never-network")
    with factory.begin() as db:
        review.inspect(db, at=clock[0])
    # Config was renewed but the 15s health scan has not run yet.
    setup(monkeypatch, end=datetime(2026, 12, 21, tzinfo=UTC))
    def forbidden(_):
        raise AssertionError("A renewed calendar must not push an old warning")
    assert not notify.deliver_once(httpx.Client(transport=httpx.MockTransport(forbidden)))
    with factory() as db:
        assert db.scalar(select(Outbox)).status == "cancelled"
        assert db.scalar(select(Notification)).ack_at is None
    clock[0] += 7 * 86400_000
    with factory.begin() as db:
        review.inspect(db, at=clock[0])
    calls = []
    def accept(request):
        calls.append(request)
        return httpx.Response(200, json={"id": "calendar-reminder-fixture"})
    client = httpx.Client(transport=httpx.MockTransport(accept))
    assert notify.deliver_once(client)
    assert not notify.deliver_once(client)
    assert len(calls) == 1
    with factory() as db:
        assert len(list(db.scalars(select(Notification)))) == 2
        assert {n.status for n in db.scalars(select(Notification))} == {"resolved", "server_accepted"}
