"""Review state is per event and independent of alert edits, phone delivery and trading."""
import json
from uuid import uuid4

import pytest
from alerts import chart_alert_application as app
from alerts.capabilities.chart_alerts import ReviewUpdate, update_review
from alerts.capabilities.context import CapabilityError
from alerts.chart_alert_service import consume, create, edit
from alerts.storage import Outbox
from sqlalchemy import select
from test_chart_alert_service import config, sample


def test_paired_crossing_and_claim(database):
    session = str(uuid4())
    with database.begin() as db:
        observe = config(assistant_review={"focus": "确认收盘", "plan_id": "example", "plan_version": 2})
        normal = config(notify_ntfy=True)
        assert "assistant_review" not in normal.model_dump(mode="json")
        wake = create(db, "wake", observe, at=300000).id
        phone = create(db, "phone", normal, at=300000).id
        for rule in (wake, phone):
            consume(db, rule, sample(1, 9), detected_at=300001)
            consume(db, rule, sample(2, 11), detected_at=600001)
            assert consume(db, rule, sample(2, 11), detected_at=600002) is None
        edit(db, wake, 1, normal, at=700000)
        event, = app.events(db, limit=1, review_status="pending")
        assert event["alert_id"] == wake and event["delivery_status"] == "web_only"
        assert event["evidence"]["config"]["assistant_review"]["plan_version"] == 2
        ordinary, = app.events(db, alert_id=phone)
        assert ordinary["assistant_review"] is None and ordinary["delivery_status"] == "pending"
        assert db.scalar(select(Outbox.notification_id)) == ordinary["notification_id"]

        def change(status, thread=session, event_id=event["id"]):
            return update_review(None, ReviewUpdate(idempotency_key="test", event_id=event_id, status=status,
                                 session_id=thread, summary="观察记录"), db)

        with pytest.raises(CapabilityError):
            change("running", event_id=ordinary["id"])
        change("running")
        with pytest.raises(CapabilityError):
            change("completed", str(uuid4()))
        change("completed")
        with pytest.raises(CapabilityError):
            change("running")
        db.flush()
        assert app.events(db, review_status="pending") == []
        assert app.read_event(db, event["id"])["assistant_review"] == {
            "status": "completed", "session_id": session, "summary": "观察记录"}


@pytest.mark.asyncio
async def test_restart_and_expiry_never_reissue_a_turn(tmp_path, monkeypatch):
    from scripts import alert_observer as runner

    sid = str(uuid4())
    path = tmp_path / "sessions/2026/12/07" / f"rollout-test-{sid}.jsonl"
    path.parent.mkdir(parents=True)
    def log(kind, **kw):
        return json.dumps({"type": "event_msg", "payload": {"type": kind, **kw}})

    path.write_text("\n".join([log("task_started"), log("item_completed", item={"type": "UserMessage",
        "content": [{"text": runner.marker("found") + "facts"}]}), log("task_complete", last_agent_message="saved"),
        log("task_started"), log("user_message", message="other"), log("task_complete", last_agent_message="later")]))
    outcomes = []
    async def call(name, body):
        if name == runner.WRITE:
            outcomes.append((body["event_id"], body["status"], body["summary"]))
        elif body["review_status"] == "running":
            return {"items": [{"id": key, "assistant_review": {"session_id": sid}} for key in ("found", "unknown")]}
        else:
            return {"items": [{"id": "old", "occurred_at": 1, "evidence": {"config": {}}}]}
    await runner.process(call, tmp_path, tmp_path, 900)
    assert outcomes[0] == ("found", "completed", "saved")
    assert [row[:2] for row in outcomes[1:]] == [("unknown", "uncertain"), ("old", "expired")]


@pytest.mark.asyncio
async def test_weekly_bootstrap_error_is_attached_to_event(tmp_path, monkeypatch):
    import time

    from scripts import alert_observer as runner

    event = {"id": "new-week", "occurred_at": time.time() * 1000, "evidence": {"config": {}}}
    writes = []
    async def call(name, body):
        if name == runner.WRITE:
            writes.append(body)
        else:
            return {"items": [event] if body["review_status"] == "pending" else []}

    def unavailable(*_):
        raise RuntimeError("model endpoint unavailable")

    monkeypatch.setattr(runner, "weekly_session", unavailable)
    await runner.process(call, tmp_path, tmp_path, 900)
    assert [(w["event_id"], w["status"], w["session_id"]) for w in writes] == [("new-week", "failed", None)]
