from types import SimpleNamespace

import pytest
from alerts.trading.candle_quality import (
    BOUNDED,
    LIMITS,
    MINUTE,
    STRICT,
    assess,
    inspect_bar,
    read_quality,
)


def candle(count, **changes):
    return {
        "start": 0,
        "end": count * MINUTE,
        "open": "10",
        "high": "12",
        "low": "9",
        "close": "11",
        "complete": False,
        "source_confirmed": True,
        **changes,
    }


def facts(frame="H4", gaps=(4,), closed=(), **changes):
    count = {"D1": 1440, "H4": 240, "H1": 60}[frame]
    bar = candle(count, **changes)
    expected = [i * MINUTE for i in range(count) if i not in closed]
    return inspect_bar(
        bar,
        frame,
        bar["end"],
        expected=expected,
        observed=[i for i in expected if i // MINUTE not in gaps],
    )


@pytest.mark.parametrize("frame", list(LIMITS))
def test_thresholds(frame):
    total, run = LIMITS[frame]
    assert facts(frame, list(range(3, total * 2 + 3, 2))).grade == "B"
    assert facts(frame, list(range(3, total * 2 + 5, 2))).grade == "C"
    assert facts(frame, list(range(1, run + 1))).grade == "B"
    assert facts(frame, list(range(1, run + 2))).grade == "C"


def test_use_specific_evidence_and_breaks():
    sample = facts(gaps=(2, 4, 5), closed=(3,))
    assert sample.longest == 2
    assert assess(sample, "close", BOUNDED).allowed
    assert not assess(sample, "close", STRICT).allowed
    for purpose in ("high", "low", "atr", "unknown"):
        assert not assess(sample, purpose, BOUNDED).allowed
    assert not assess(facts(gaps=(0,)), "open", BOUNDED).allowed
    for index in (236, 237, 238):
        tail = facts(gaps=(index,), closed=(239,))
        assert assess(tail, "index", BOUNDED).allowed
        assert not assess(tail, "close", BOUNDED).allowed
    assert not assess(sample, "close", "unknown").allowed


@pytest.mark.parametrize(
    "changes",
    [
        {"source_confirmed": False},
        {"session_conflict": True},
        {"close": "NaN"},
        {"high": "1"},
        {"open": "-1"},
        {"time_closed": False},
        {"observed_minutes": 240},
        {"complete": True},
    ],
)
def test_conflict_rejected(changes):
    assert facts(**changes).grade == "C"


def test_unknown_minutes_not_inferred_from_count():
    bar = candle(60, observed_minutes=59)
    for observed in (None, [], [0] * 59, [MINUTE, 0], [-MINUTE], [bar["end"]]):
        assert (
            inspect_bar(
                bar,
                "H1",
                bar["end"],
                expected=list(range(0, bar["end"], MINUTE)),
                observed=observed,
            ).grade
            == "C"
        )


@pytest.mark.parametrize("seam", [0, 30 * MINUTE, 60 * MINUTE])
def test_fixed_input_reconstruction_across_seam(monkeypatch, seam):
    from alerts import composite_series

    binding = SimpleNamespace(
        timeframe="H1", calendar="utc0", revision_id="r", history_version_id="h", composite_id="c"
    )
    bars = [candle(60, observed_minutes=59, composite_revision_id="r", input_revision=7)]
    profile = dict(
        revision="fixture",
        source_session=dict(
            source="fx",
            channel="feed",
            environment="demo",
            provider_symbol="EURUSD",
            account_scope="public",
            timezone="UTC",
            reviewed_start="1970-01-01T00:00:00Z",
            reviewed_end="1971-01-01T00:00:00Z",
            evidence_url="https://example.com/session",
            applicability="fixture",
        ),
    )
    raw = [
        dict(candle(1, complete=True), start=i * MINUTE, end=(i + 1) * MINUTE)
        for i in range(60)
        if i != 4
    ]

    def reader(db, composite, frame, left, right, **kw):
        assert frame == "M1" and kw["input_revision"] == 7 and kw["permission_scope"] == "private"
        return dict(input_revision=7, revision_id="r", history_version_id="h", bars=raw)

    monkeypatch.setattr(composite_series, "read_window", reader)

    def read(profiles=(profile, profile), watermark=60 * MINUTE):
        return read_quality(
            None, binding, bars, 60 * MINUTE, context=("private", seam, 7, profiles, 0, watermark)
        )[0]

    assert read().grade == "B"
    assert read(({}, {})).grade == "C"
    assert read(watermark=59 * MINUTE).grade == ("C" if seam < 60 * MINUTE else "B")
    for key, wrong in dict(
        input_revision=6, composite_revision_id="other", parent_version_id="h2"
    ).items():
        old = bars[0].copy()
        bars[0][key] = wrong
        assert read().reason == "REVISION_MISMATCH"
        bars[0] = old
    raw[1]["high"] = "15"
    assert read().grade == "C"
