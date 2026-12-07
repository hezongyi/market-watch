"""Finite calendar review reminders. Never extend a profile or enable trading."""

import hashlib
import json
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select

from .calendar_profile import session_from
from .config import settings
from .history_catalog import account_scope
from .storage import Notification, Outbox

SYMBOLS = ("EUR_USD", "USD_CAD", "XAU_USD")
LEAD_MS = 24 * 3600_000
PREFIX = "session-review:"


def reviews(*, at):
    """Return only the three MVP sources bound to the configured Practice account."""
    groups = defaultdict(list)
    if not settings.oanda_account_id:
        return []
    scope = account_scope()
    for symbol in SYMBOLS:
        profile = settings.oanda_live_session_profiles.get(symbol)
        session = session_from(profile)
        if not session or any(getattr(session, key) != value for key, value in {
            "source": "oanda", "channel": "v20", "environment": "practice",
            "provider_symbol": symbol, "account_scope": scope,
        }.items()):
            continue
        start, end = (int(t.timestamp() * 1000) for t in
                      (session.reviewed_start, session.reviewed_end))
        groups[(start, end)].append((symbol, profile["revision"]))
    result = []
    for (start, end), entries in sorted(groups.items()):
        key = hashlib.sha256(json.dumps([scope, start, end, sorted(entries)]).encode()).hexdigest()
        stage = "expired" if at >= end else "expiring" if end - at <= LEAD_MS else None
        result.append({"review_key": key, "symbols": sorted(s for s, _ in entries),
                       "reviewed_end": end, "remind_at": end - LEAD_MS, "stage": stage})
    return result


def current_notice(note, *, at):
    context = note.payload.get("context", {}).get("session_review", {})
    return any(row["review_key"] == context.get("review_key") and row["stage"] == context.get("stage")
               for row in reviews(at=at))


def inspect(db, *, at):
    current = reviews(at=at)
    # A renewal resolves the old warning, but never acknowledges it for the user.
    for note in db.scalars(select(Notification).where(Notification.kind == "system",
            Notification.payload["incident_id"].as_string().like(PREFIX + "%")).with_for_update()):
        if note.payload.get("resolved_at") or current_notice(note, at=at):
            continue
        note.payload = {**note.payload, "resolved_at": at}
        row = db.scalar(select(Outbox).where(Outbox.notification_id == note.id).with_for_update())
        if row and row.status in {"pending", "blocked", "sending"}:
            row.status = "cancelled"
            if not note.ack_at:
                note.status = "resolved"
    for review in current:
        if not review["stage"]:
            continue
        incident = PREFIX + review["review_key"] + ":" + review["stage"]
        ident = str(uuid.uuid5(uuid.NAMESPACE_URL, incident))
        if db.get(Notification, ident):
            continue
        deadline = datetime.fromtimestamp(review["reviewed_end"] / 1000, UTC)
        local = deadline.astimezone(ZoneInfo("Asia/Singapore")).strftime("%Y-%m-%d %H:%M")
        title = "分析源日历已到期" if review["stage"] == "expired" else "分析源日历将在24小时内到期"
        message = (f"{', '.join(review['symbols'])} 的审核窗截止 {local}（新加坡时间）。"
                   "请重新核对 OANDA SG 官方常规时段及假日安排，再更新有限审核窗。"
                   "到期后动态条件会等待有效日历；此提醒不会续期、批准计划或执行交易。")
        db.add(Notification(id=ident, kind="system", status="pending", created_at=at,
            payload={"title": title, "message": message, "incident_id": incident,
                     "context": {"session_review": review}}))
        db.flush()
        db.add(Outbox(notification_id=ident, next_at=at))
    return current
