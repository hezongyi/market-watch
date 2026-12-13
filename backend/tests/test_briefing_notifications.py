"""Briefing history is retained, while old undelivered notices are ignored."""

from alerts import notify
from alerts.storage import Notification, Outbox, now_ms
from sqlalchemy import select


def test_retired_briefing_notification_is_not_claimed(database, monkeypatch):
    monkeypatch.setattr(notify.settings, "ntfy_topic", "test-only-topic")
    monkeypatch.setattr(notify.settings, "delivery_enabled", True)
    at = now_ms()
    with database.begin() as db:
        db.add(Notification(
            id="retired-briefing-notice", kind="briefing", payload={"report_id": "old"},
            status="pending", created_at=at,
        ))
        db.flush()
        db.add(Outbox(
            id="retired-briefing-outbox", notification_id="retired-briefing-notice",
            status="pending", attempts=0, next_at=at,
        ))

    assert notify.claim() is None
    with database() as db:
        row = db.get(Outbox, "retired-briefing-outbox")
        assert row.status == "pending"
