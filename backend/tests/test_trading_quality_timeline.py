"""Versioned one-shot signal replay with deterministic origin and explicit calendar."""

from decimal import Decimal

import pytest
from alerts.trading.entry_signal import freeze

from scripts.oms_quality_timeline import timeline

HOUR = 3600000


def archive(frame="H1", symbol="EURUSD", direction="below"):
    unit = HOUR * {"H1": 1, "H4": 4, "D1": 24}[frame]
    periods = [(i * unit, (i + 1) * unit) for i in range(24)]
    binding = dict(
        composite_id="c",
        revision_id="r",
        mapping_id="m",
        history_version_id="h",
        timeframe=frame,
        calendar="utc0",
    )
    signal = dict(
        **binding,
        basis="trend",
        direction=direction,
        points=[dict(start=i * unit, field="price", price="100") for i in (1, 3)],
    )
    rule = dict(
        symbol=symbol,
        started=20 * unit,
        deadline=24 * unit,
        signal=signal,
        stop="105" if direction == "below" else "95",
        lot_cap="1",
        budget_usd="10",
        contract=dict(
            symbol=symbol,
            version="1",
            tick_size="0.1",
            tick_value="1",
            lot_min="0.01",
            lot_step="0.01",
        ),
    )
    versions = []
    for value in range(1, 4):
        bars = []
        for i, (start, end) in enumerate(periods[: 20 + value]):
            close = "99" if (i in (20, 22)) == (direction == "below") else "101"
            bars.append(
                dict(
                    start=start,
                    end=end,
                    open="100",
                    high="102",
                    low="98",
                    close=close,
                    complete=True,
                    source_confirmed=True,
                    input_revision=value,
                    composite_revision_id="r",
                    observed_minutes=unit // 60000,
                )
            )
        versions.append(
            dict(
                **binding,
                symbol=symbol,
                visible_at=(20 + value) * unit + 1000,
                calendar_hash="fixture",
                input_revision=value,
                bars=bars,
            )
        )
    data = dict(
        rule=rule,
        versions=versions,
        calendar_hash="fixture",
        atr_origin=0,
        scheduled_periods=periods,
    )
    params = dict(
        symbol=symbol,
        frame=frame,
        left=0,
        right=24 * unit,
        as_of=24 * unit,
        policy="confirmed_gaps_v1",
    )
    return data, params


@pytest.mark.parametrize("direction", ["below", "above"])
@pytest.mark.parametrize("symbol", ["EURUSD", "USDCAD", "XAUUSD"])
@pytest.mark.parametrize("frame", ["H1", "H4", "D1"])
def test_intact_first_cross_and_original_risk(direction, symbol, frame):
    data, params = archive(frame, symbol, direction)
    result = timeline(data, **params)
    rule = data["rule"]
    first = data["versions"][0]["bars"][-1]
    old = freeze(
        first,
        "100",
        direction,
        "4",
        started=rule["started"],
        cutoff=rule["deadline"],
        window_ms=300000,
        previous="101" if direction == "below" else "99",
        prior_level="100",
    )
    assert result["status"] == "INPUTS_READY"
    assert result["observed"]["close_at"] == old["observed_at"]
    assert Decimal(result["observed"]["threshold"]) == Decimal(old["threshold"])
    assert Decimal(result["atr"]) == Decimal(old["atr14"])
    assert result["observed"]["deadline"] == old["execution_deadline"]
    assert Decimal(result["lots"]) == Decimal("0.16")
    assert Decimal(result["estimated_usd"]) == Decimal("9.6")
    assert len(result["events"]) == 1


def test_no_later_cross_while_first_is_unknown():
    data, params = archive()
    del data["versions"][0]["bars"][-1]
    assert timeline(data, **{**params, "as_of": 21 * HOUR + 1000})["status"] == "PENDING"
    assert (
        timeline(data, **{**params, "as_of": 21 * HOUR + 300000})["status"] == "MISSED_VERIFICATION"
    )
    result = timeline(data, **params)
    assert result["status"] == "ENTRY_WINDOW_MISSED"
    assert result["observed"]["start"] == 20 * HOUR
    assert [r["reason"] for r in result["events"]] == ["MISSING_PERIOD", "ENTRY_WINDOW_MISSED"]


def test_recovered_at_window_and_first_no_cross():
    data, params = archive()
    data["versions"][0]["bars"].pop()
    data["versions"][1]["visible_at"] = 21 * HOUR + 299999
    assert timeline(data, **params)["status"] == "INPUTS_READY"
    data["versions"][1]["visible_at"] += 1
    assert timeline(data, **params)["status"] == "ENTRY_WINDOW_MISSED"
    for page in data["versions"][1:]:
        page["bars"][20]["close"] = "101"
    result = timeline(data, **params)
    assert result["status"] == "INPUTS_READY" and result["observed"]["start"] == 22 * HOUR


def test_revision_and_foreign_calendar_refused():
    data, params = archive()
    data["versions"][0]["bars"][20]["close"] = "101"
    assert timeline(data, **params)["status"] == "SOURCE_BINDING_CHANGED"
    data["versions"][1]["calendar_hash"] = "other"
    assert timeline(data, **params)["status"] == "SOURCE_BINDING_CHANGED"


def test_b_close_cannot_bypass_atr():
    data, params = archive()
    for page in data["versions"]:
        row = page["bars"][20]
        all_minutes = list(range(row["start"], row["end"], 60000))
        row.update(
            complete=False,
            observed_minutes=59,
            minutes=dict(expected=all_minutes, observed=all_minutes[:3] + all_minutes[4:]),
        )
    result = timeline(data, **params)
    assert result["events"][0]["reason"] == "ATR_COVERAGE"
    assert result["status"] == "ENTRY_WINDOW_MISSED"
    assert result["observed"]["start"] == 20 * HOUR


def test_schedule_cannot_omit_a_lost_bucket():
    data, params = archive()
    data["scheduled_periods"].pop(16)
    with pytest.raises(ValueError, match="gap in schedule"):
        timeline(data, **params)


def test_missing_old_seed_and_order_reversal():
    data, params = archive()
    for page in data["versions"]:
        page["bars"].pop(0)
    result = timeline(data, **params)
    assert result["status"] == "ENTRY_WINDOW_MISSED"
    assert result["events"][0]["reason"] == "ATR_COVERAGE"
    data["versions"][0]["bars"].reverse()
    with pytest.raises(ValueError, match="unordered"):
        timeline(data, **params)


def test_replay_cli(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path

    data, _ = archive()
    source = tmp_path / "snap.json"
    dest = tmp_path / "out.json"
    source.write_text(json.dumps(data))
    subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[2] / "scripts/replay_oms_candle_quality.py"),
            "--symbol",
            "EURUSD",
            "--timeframe",
            "H1",
            "--from",
            "1970-01-01T00:00Z",
            "--to",
            "1970-01-02T00:00Z",
            "--as-of",
            "1970-01-01T21:01Z",
            "--policy",
            "confirmed_gaps_v1",
            "--snapshot",
            str(source),
            "--output",
            str(dest),
        ],
        check=True,
    )
    report = json.loads(dest.read_text())
    assert report["status"] == "INPUTS_READY" and report["input_revision"] == 1


def test_same_revision_cannot_rewrite_a_published_bar():
    data, params = archive()
    first, second, _ = data["versions"]
    first["bars"].pop()
    second["input_revision"] = 1
    for row in second["bars"]:
        row["input_revision"] = 1
    second["bars"][0]["high"] = "103"
    assert timeline(data, **params)["status"] == "SOURCE_BINDING_CHANGED"


def test_decision_export_roundtrip(monkeypatch):
    from types import SimpleNamespace as NS

    from alerts import composite_chart
    from alerts.trading import candle_quality, managed_exit

    from scripts.oms_input_archive import timeline_export

    data, params = archive()
    rule = dict(data["rule"], plan_id="private", version=1, step_id="entry")
    source = rule["signal"]
    page = data["versions"][0]
    stamp = page["visible_at"]
    payload = {
        **source,
        "symbol": "EURUSD",
        "version": 1,
        "step_id": "entry",
        "checked_at": stamp,
        "close_at": 21 * HOUR,
        "evidence": dict(checked_revision=1),
    }
    source["quality"] = dict(policy="confirmed_gaps_v1", plan_id="private", policy_hash="test")
    approved = NS(
        account_id="private-account",
        approved_at=1,
        spec={
            "steps": [dict(id="entry", intent={"symbol": "EURUSD"}, condition={"signal": source})]
        },
    )
    db = NS(
        get=lambda *a: approved, scalars=lambda q: [NS(payload=payload)], scalar=lambda q: stamp - 1
    )
    monkeypatch.setattr(
        candle_quality, "source_context", lambda *a: ("workspace:default", 0, 1, ({}, {}), 0, stamp)
    )
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *a: data["scheduled_periods"])
    monkeypatch.setattr(
        composite_chart, "chart_page", lambda *a, **k: dict(page, pending=[], has_more=False)
    )
    report = dict(
        as_of=params["as_of"],
        revision="r",
        history="h",
        symbol="EURUSD",
        published_at=0,
        input_revision=1,
        archive={"chain": "fixture"},
    )
    result = timeline_export(db, NS(id="private-account"), report, rule)
    assert "private" not in str(result)
    assert timeline(result, **params)["status"] == "INPUTS_READY"
    db.scalar = lambda q: stamp + 1
    with pytest.raises(ValueError, match="not visible"):
        timeline_export(db, NS(id="private-account"), report, rule)
