"""Regression for the 512-row history page preceding an approved trend."""

from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import entry_signal, managed_exit
from alerts.trading.schemas import PriceSignal


def trend():
    return PriceSignal(
        basis="trend",
        timeframe="H4",
        direction="below",
        composite_id="series",
        revision_id="v1",
        calendar="ny17",
        points=[dict(start=i, field="high", price=str(10 + i)) for i in (510, 511)],
    )


def history():
    return [
        dict(
            start=i,
            end=i + 1,
            complete=True,
            source_confirmed=True,
            open="10",
            high=str(10 + i),
            low="8",
            close="9",
        )
        for i in range(1, 513)
    ]


def test_scope_is_opt_in_and_trims_only_unrelated_history(monkeypatch):
    rows = history()
    monkeypatch.setattr(managed_exit, "candles_covering", lambda *_: rows)

    def run(**kw):
        return entry_signal.curve(None, trend(), "EURUSD", 513, **kw)[2:]

    assert run() == (Decimal(521), Decimal(522))
    rows[0]["complete"] = False
    with pytest.raises(CapabilityError):
        run()
    assert run(scoped=True) == (Decimal(521), Decimal(522))
    rows[-1]["complete"] = False
    with pytest.raises(CapabilityError):
        run(scoped=True)
    rows[-1]["complete"] = True
    del rows[-3]
    with pytest.raises(CapabilityError):
        run(scoped=True)


@pytest.mark.parametrize("frame", ["H1", "H4", "D1"])
def test_known_truth_close_gaps(frame):
    from scripts.replay_oms_candle_quality import synthetic

    for policy in ("anchor_scope_v1", "confirmed_gaps_v1"):
        result = synthetic(frame, policy)
        assert result["counts"]["false_entries"] == 0
        assert result["counts"]["unsafe_extremes"] == 0
        assert result["counts"]["joint_cross"] == 2
        assert result["counts"]["missed"] == len(result["differences"])
