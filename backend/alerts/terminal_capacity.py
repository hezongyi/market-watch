"""MT4 provisional minute watchdog. Confirmation and notification never submit orders."""

from sqlalchemy import func, select

from .display_observations import TERMINAL_LIMIT, admission_lock, reclaim_terminal
from .storage import Audit, MarketDataset, ObservedMinute, Preference

PREFIX = "mt4_backlog:"
WARN = 30
HIGH = TERMINAL_LIMIT * 4 // 5
RESET = 10


def candidates(db):
    # Include idle streams with a prior incident even after the last row retired.
    flagged = {k.split(":", 1)[1] for k in db.scalars(select(Preference.key).where(
        Preference.key.startswith(PREFIX) | Preference.key.startswith("display_capacity:")))}
    counts = select(ObservedMinute.dataset_id).group_by(ObservedMinute.dataset_id).having(
        func.count() >= 4)
    return list(db.scalars(select(MarketDataset.id).where(
        MarketDataset.identity["source"].as_string() == "mt4",
        MarketDataset.id.in_(counts) | MarketDataset.id.in_(flagged)
    ).order_by(MarketDataset.id)))


def inspect_stream(db, dataset_id, at):
    from .mt4_continuation import current
    from .notification_policy import resolve_runtime_notices
    from .notification_runtime import _queue_system_notice

    dataset = db.get(MarketDataset, dataset_id)
    if not dataset or dataset.identity["source"] != "mt4":
        return
    admission_lock(db)
    used = reclaim_terminal(db, dataset_id)
    exhausted = db.get(Preference, "display_capacity:" + dataset_id)
    if exhausted and used < TERMINAL_LIMIT:
        db.delete(exhausted)
        db.add(Audit(kind="display_capacity_restored", details={"dataset": dataset_id, "used": used}))
    key = PREFIX + dataset_id
    prior = db.get(Preference, key)
    if not prior and used < WARN:
        return
    if used < RESET or not current(db, dataset.identity):
        if prior:
            resolve_runtime_notices(db, [prior.value["notice"]], at=at)
            db.add(Audit(kind="mt4_backlog_resolved", details={"dataset": dataset_id, "used": used}))
            db.delete(prior)
        return
    level = 3 if used >= TERMINAL_LIMIT else 2 if used >= HIGH else 1
    old = prior.value if prior else {}
    status = dict(old, used=used, limit=TERMINAL_LIMIT, checked_at=at)
    if level > old.get("level", 0):
        if old:
            resolve_runtime_notices(db, [old["notice"]], at=at)
        label = "模拟" if dataset.identity["environment"] == "demo" else "实盘"
        symbol = dataset.identity["provider_symbol"]
        title = {1: "分钟行情积压", 2: "分钟缓存即将用满", 3: "分钟缓存已满"}[level]
        note = _queue_system_notice(
            db, title=f"{label} {symbol} · {title}",
            message=f"分钟缓存已用 {used}/{TERMINAL_LIMIT} 条。系统正在自动核对，"
                    "请检查分钟行情是否持续更新。已有挂单仍可能成交，请勿重复下单。",
            incident_id=f"mt4-backlog:{dataset_id}:{at}", at=at)
        status.update(level=level, notice=note.id, since=old.get("since", at))
        db.add(Audit(kind="mt4_backlog_warning", details={"dataset": dataset_id, "used": used, "level": level}))
    if prior:
        prior.value = status
    else:
        db.add(Preference(key=key, value=status))


def plan_backlogs(db, specs):
    """Expose only capacity facts for the plan's own pinned market inputs."""
    from .storage import RealtimeMapping
    from .trading.references import bindings

    ids = {b["mapping_id"] for spec in specs for b in bindings(spec) if b.get("mapping_id")}
    if not ids:
        return {}
    rows = db.execute(select(RealtimeMapping.id, Preference.value).join(
        Preference, Preference.key == PREFIX + RealtimeMapping.target_dataset_id
    ).where(RealtimeMapping.id.in_(ids)))
    return {key: {k: value[k] for k in ("used", "limit", "checked_at")} for key, value in rows}
