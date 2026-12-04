"""Late source snapshots get bounded refreshes, never invented missing bars."""

from types import SimpleNamespace

import pytest
from alerts import history_mode_maintenance as maintenance
from alerts.history_maintenance import configuration_revision
from test_native_history_archive import stamp


def context(**identity):
    dataset = SimpleNamespace(identity={"source": "akshare", "provider_symbol": "HKEX:01810",
        "source_family": "sina-hk", **identity})
    observed = stamp("2026-11-23T10:00:00")
    frame = SimpleNamespace(timeframe="D1", end=observed, observed_at=observed)
    plan = SimpleNamespace(frequency="daily")
    rule = {"schedule": "daily", "next_due": observed + 86400000}
    return dataset, frame, plan, rule


def test_late_snapshot_rechecks_twice_then_stops_on_holidays(monkeypatch):
    dataset, frame, plan, rule = context()
    now = frame.observed_at
    monkeypatch.setattr(maintenance, "now_ms", lambda: now)
    old = stamp("2026-11-20T08:10:00")
    for attempt in (1, 2):
        maintenance.retry_late_daily_publication(plan, dataset, frame, old, rule)
        assert rule["publication_retries"] == attempt
        assert rule["next_due"] == now + 3 * 3600000
        now += 3 * 3600000
        frame.end = frame.observed_at = now
        rule["next_due"] = stamp("2026-11-24T10:00:00")
    maintenance.retry_late_daily_publication(plan, dataset, frame, old, rule)
    assert rule["publication_retries"] == 2
    assert rule["next_due"] == stamp("2026-11-24T10:00:00")


def test_published_day_stops_followups_and_does_not_change_configuration(monkeypatch):
    dataset, frame, plan, rule = context()
    monkeypatch.setattr(maintenance, "now_ms", lambda: frame.observed_at)
    plan.__dict__.update(target_start=0, timeframes=["D1"], timezone="Asia/Hong_Kong",
        daily_minute=1080, overlap_minutes=0, paused=False, archived=False, frame_plan={"D1": rule})
    revision = configuration_revision(plan)
    maintenance.retry_late_daily_publication(plan, dataset, frame, stamp("2026-11-20T08:10:00"), rule)
    assert configuration_revision(plan) == revision
    rule["next_due"] = stamp("2026-11-24T10:00:00")
    maintenance.retry_late_daily_publication(plan, dataset, frame, stamp("2026-11-23T08:10:00"), rule)
    assert rule["next_due"] == stamp("2026-11-24T10:00:00")


@pytest.mark.parametrize("case", ["weekend", "before_close", "once", "interval", "minute", "yahoo", "futures"])
def test_no_followup_outside_daily_stock_publication(case):
    dataset, frame, plan, rule = context()
    if case == "weekend":
        frame.end = frame.observed_at = stamp("2026-11-22T10:00:00")
    elif case == "before_close":
        frame.end = stamp("2026-11-23T06:00:00")
    elif case == "once":
        plan.frequency = "once"
    elif case == "interval":
        rule["schedule"] = "interval"
    elif case == "minute":
        frame.timeframe = "M1"
    elif case == "yahoo":
        dataset.identity["source"] = "yahoo"
    else:
        dataset.identity.update(provider_symbol="SHFE:RB0", source_family="sina-futures")
    before = dict(rule)
    maintenance.retry_late_daily_publication(plan, dataset, frame, stamp("2026-11-20T08:10:00"), rule)
    assert rule == before


def test_late_hk_publication_updates_the_original_archive_pipeline(database, monkeypatch):
    from alerts import history_maintenance, native_history_archive, storage
    from alerts.history_artifacts import read_artifact
    from alerts.provider_akshare import collection_identity
    from alerts.source_registry import link_frame_source
    from alerts.storage import DatasetMaintenance, HistoryVersion
    from test_history_modes import mode_identity, native_bar, register_mode
    from test_native_history_archive import Adapter, run

    now = stamp("2026-11-23T10:00:00")
    for module in (maintenance, history_maintenance, native_history_archive, storage):
        monkeypatch.setattr(module, "now_ms", lambda: now)
    identity = mode_identity(source="akshare", channel="native", provider_symbol="HKEX:01810",
        source_family="sina-hk", trading_date_rule="supplier-trading-date-v1")
    with database.begin() as db:
        dataset, _ = register_mode(db, identity)
        link_frame_source(db, dataset, "D1", collection_identity(identity, "D1"))
        history_maintenance.configure(db, dataset.id, target_start=stamp("2026-11-19"),
            timeframes=["D1", "W1", "MN"], timezone="Asia/Hong_Kong", daily_minute=1080)
    def bar(day):
        return native_bar(start=stamp(day), end=stamp(day + "T08:10:00"),
            source_label=day, trading_date=day,
            adjustment_basis={"kind": "sina_qfq_factor", "value": "1"})
    first = run(database, identity.key, "2026-11-23T09:59:00", Adapter({"D1": [bar("2026-11-20")]}))
    with database() as db:
        plan = db.get(DatasetMaintenance, identity.key)
        assert plan.next_at == now + 3 * 3600000
        assert db.get(HistoryVersion, first).status == "published"
        assert read_artifact(db, first, "D1")[-1]["trading_date"] == "2026-11-20"
    now += 3 * 3600000
    assert history_maintenance.schedule_tick()
    with database() as db:
        second = db.get(DatasetMaintenance, identity.key).active_version_id
    from test_native_history_archive import drain
    drain(second, Adapter({"D1": [bar("2026-11-20"), bar("2026-11-23")]}))
    with database() as db:
        assert read_artifact(db, first, "D1")[-1]["trading_date"] == "2026-11-20"
        assert read_artifact(db, second, "D1")[-1]["trading_date"] == "2026-11-23"
        assert all(read_artifact(db, second, frame) for frame in ("W1", "MN"))
        assert db.get(DatasetMaintenance, identity.key).next_at == stamp("2026-11-24T10:00:00")
