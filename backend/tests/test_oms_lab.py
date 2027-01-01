import pytest
from alerts.simulation.market import Tape, synthetic_snapshot
from alerts.simulation.terminal import VirtualTerminal

START = 1791277200000


def test_reading_snapshot_does_not_refresh_price():
    market = Tape(START)
    terminal = VirtualTerminal(market, synthetic_snapshot(market))
    try:
        market.advance(START + 60_000)
        assert terminal.snapshot()["captured_at"] == START + 60_000
        assert terminal.snapshot()["quotes"]["EURUSD"]["observed_at"] == START
    finally:
        terminal.close()


def test_quote_order_and_closed_bar():
    tape = Tape(START)
    tape.quote("EURUSD", "1.10020", "1.10030")
    tape.advance(START + 60_000)
    tape.quote("EURUSD", "1.10010", "1.10020")
    assert tape.closed("EURUSD", "M1", tape.at)[-1]["high"] == "1.10020"
    with pytest.raises(ValueError):
        tape.advance(START - 1)
    with pytest.raises(ValueError):
        tape.quote("EURUSD", "1.1", "1.0")


def test_weekend_rejects_quote_without_refreshing_book():
    tape = Tape(START)
    tape.quote("EURUSD", "1.10000", "1.10010")
    tape.advance(START + 4 * 86400000)
    with pytest.raises(ValueError, match="closed"):
        tape.quote("EURUSD", "1.20000", "1.20010")
    assert tape.quotes["EURUSD"]["observed_at"] == START
    tape.advance(START + 6 * 86400000)
    tape.quote("EURUSD", "1.20000", "1.20010")
    assert len(tape.closed("EURUSD", "H1", tape.at)) == 1


def test_isolated_cli_and_negative_controls():
    from copy import deepcopy

    from alerts.simulation.example import verify
    from alerts.simulation.sandbox import execute

    report = execute()
    assert [case["issues"] for case in report["cases"]] == [[], []]
    assert report["cases"] == execute()["cases"]
    for case in report["cases"]:
        for error in ("price", "stop", "duplicate", "early"):
            trace = deepcopy(case["trace"])
            if error == "price":
                trace[1]["orders"][0][2] = "1.23456"
            elif error == "stop":
                trace[3]["orders"][1][3] = "0"
            elif error == "duplicate":
                trace[0]["actions"].append(trace[0]["actions"][0])
            else:
                trace[2]["state"] = "completed"
            assert verify(case["side"] == "buy", trace, case["events"])


def test_missing_sandbox_rejected(monkeypatch):
    from alerts.simulation.sandbox import restrict

    monkeypatch.delenv("ALERTS_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="Invalid sandbox"):
        restrict()


@pytest.mark.parametrize("buy", [True, False])
def test_broker_restart_without_oms(tmp_path, buy):
    from adapters.mt4.agent.journal import digest

    market = Tape(START)
    snap = synthetic_snapshot(market)
    path = tmp_path / "book"
    terminal = VirtualTerminal(market, snap, path)
    payload = dict(
        action="open",
        order_type="buy_stop" if buy else "sell_stop",
        symbol="EURUSD",
        lots="0.01",
        price="1.10100" if buy else "1.09900",
        sl="1.10000",
        gtc=True,
    )
    frame = dict(
        command_id="one",
        identity=snap["identity"],
        expires_at=START + 1,
        intent_hash=digest(payload),
        payload=payload,
    )
    receipt = terminal.execute(frame)
    terminal.close()
    market.advance(START + 1000)
    terminal = VirtualTerminal(market, snap, path)
    try:
        assert terminal.execute(frame) == receipt
        market.quote("EURUSD", *(("1.10089", "1.10099") if buy else ("1.09901", "1.09911")))
        assert terminal.snapshot()["orders"][0]["status"] == "pending"
        market.quote("EURUSD", *(("1.10090", "1.10100") if buy else ("1.09900", "1.09910")))
        assert terminal.snapshot()["orders"][0]["status"] == "position"
        market.quote("EURUSD", *(("1.10000", "1.10010") if buy else ("1.09990", "1.10000")))
        assert terminal.snapshot()["orders"] == []
        assert len(terminal.snapshot()["history"]) == 1
    finally:
        terminal.close()
