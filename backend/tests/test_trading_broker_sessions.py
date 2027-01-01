import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from alerts.trading import broker_sessions as sessions
from alerts.trading import session_exceptions as holidays

from adapters.mt4.agent.files import broker_sessions

DEMO = dict(broker="Dukascopy Bank SA", server="Dukascopy-DEMO-1", environment="demo")


def ms(value):
    return int(datetime.fromisoformat(value + "+00:00").timestamp() * 1000)


def metadata(at):
    result = {}
    for s in sessions.SYMBOLS:
        days = range(7) if s == "BTCUSD" else range(1, 6)
        rows = [[d, 3600 if s == "XAUUSD" else 0, 86400] for d in days]
        result[s] = dict(trade=dict(rows=rows), quote=dict(rows=rows))
    return dict(observed_at=at, symbols=result)


@pytest.mark.parametrize(
    "day,fx,metal",
    [
        ("2026-12-26T12:00", "2026-12-27T22:00", "2026-12-27T23:00"),
        ("2026-03-07T12:00", "2026-03-08T21:00", "2026-03-08T22:00"),
        ("2026-10-31T12:00", "2026-11-01T22:00", "2026-11-01T23:00"),
    ],
)
def test_weekend(day, fx, metal):
    at = ms(day)
    data = sessions.normalize(metadata(at), at)
    for symbol in sessions.SYMBOLS:
        current = sessions.schedule(DEMO, data, symbol, at)
        if symbol == "BTCUSD":
            assert current["trade"] and current["next_boundary"] is None
        else:
            assert not current["trade"] and not current["quote"]
            assert current["next_boundary"] == ms(metal if symbol == "XAUUSD" else fx)
    assert sessions.schedule(dict(DEMO, server="other"), data, "EURUSD", at) is None


def test_invalid_calendar_isolation():
    at = ms("2026-12-28T01:10")
    raw = metadata(at)
    raw["symbols"]["EURUSD"]["trade"]["rows"] = [[1, 0, 550], [1, 540, 660]]
    result = sessions.normalize(raw, at)
    assert set(result["symbols"]) == set(sessions.SYMBOLS) - {"EURUSD"}
    assert sessions.normalize(raw, at + 3 * sessions.HOUR) is None
    assert sessions.normalize(raw, at - 1) is None


def test_reconnection_does_not_confirm_prices(database):
    at = ms("2026-12-27T22:00")
    acct = SimpleNamespace(snapshot={}, identity=DEMO, id="demo", sequence=0)
    with database.begin() as db:

        def send(delta, stamp, raw=True):
            data = dict(
                captured_at=at + delta,
                ea_online=True,
                broker_online=True,
                instruments=[dict(symbol="EURUSD", trade_allowed=True)],
                pending_expiry_v1=True,
                pending_expiry_receipt_v1=True,
                quotes={"EURUSD": dict(bid="1.10", ask="1.11", observed_at=at + stamp)},
            )
            sessions.sync(db, acct, data, metadata(at + delta) if raw else None)
            acct.snapshot = data
            acct.sequence += 1
            return sessions.status(acct, "EURUSD", at + delta)["phase"]

        assert send(-1000, -1000) == "closed"
        assert send(0, -1000) == "waiting"
        assert send(0, 0) == "confirming"
        assert send(1000, 0) == "confirming"
        assert send(2000, 2000) == "open"
        acct.sequence = 0
        assert send(3000, 3000) == "confirming"
        assert send(4000, 4000) == "open"
        assert send(5000, 5000, False) == "waiting"
        assert send(6000, 6000) == "confirming"
        assert send(7000, 7000) == "open"
        assert sessions.status(acct, "EURUSD", at + 60000)["phase"] == "waiting"
        assert send(8000, -50000) == "waiting"


def test_files(tmp_path):
    terminal = SimpleNamespace(root=tmp_path, identity=DEMO)
    file = tmp_path / "sessions.json"
    at = ms("2026-12-27T22:00")
    file.write_text(json.dumps(dict(identity=DEMO, **metadata(at))))
    assert broker_sessions(terminal, at) == metadata(at)
    assert broker_sessions(terminal, at + 7200001) is None
    terminal.identity = {}
    assert broker_sessions(terminal, at) is None
    file.write_text("{")
    assert broker_sessions(terminal, at) is None


def test_closure_exact_symbol():
    at = ms("2026-12-27T22:00")
    rows = [dict(instrument_title="EUR/USD", start=at, end=at + 3600000)]
    windows = holidays.parse(rows, at)
    db = SimpleNamespace(get=lambda *a: SimpleNamespace(value=dict(windows=windows)))
    acct = SimpleNamespace(identity=DEMO)
    assert holidays.closure(db, acct, "EURUSD", at) == at + 3600000
    assert not holidays.closure(db, acct, "BTCUSD", at)
    assert not holidays.closure(db, acct, "EURUSD", at + 3600000)
    for bad in ([], {}, [dict(instrument="FX", start=at, end=at + 1)]):
        with pytest.raises(ValueError):
            holidays.parse(bad, at)


def test_schedule_conflict_vetoes_replay(database):
    from alerts.storage import Preference
    from alerts.trading import opening_execution

    at = ms("2026-12-27T22:00")
    acct = SimpleNamespace(identity=DEMO, id="demo", snapshot={})
    with database.begin() as db:
        db.add(Preference(key=holidays.KEY, value={"windows": [["EURUSD", at, at + 60000]]}))
        db.flush()
        p = dict(symbol="EURUSD", start=at, window=at + 300000, source={})
        spec = SimpleNamespace(opening_policy_v2=p)
        prep = SimpleNamespace(value={})
        assert sessions.conflicts(db, acct, "EURUSD", at, at + 300000, at)
        assert not sessions.conflicts(db, acct, "EURUSD", at + 60000, at + 300000, at)
        from unittest.mock import patch

        with patch("alerts.trading.service.event"):
            result = opening_execution.update(
                db, acct, SimpleNamespace(id="test"), spec, prep, at + 100
            )
        assert result["terminal"] == "review" and not result.get("touched")


def test_provider_failure_retains_windows(database, monkeypatch):
    import httpx
    from alerts.storage import Preference

    at = ms("2026-12-27T22:00")
    monkeypatch.setattr(holidays, "now_ms", lambda: at)
    monkeypatch.setattr(holidays, "transaction", database.begin)
    prior = ["EURUSD", at - 2 * holidays.DAY, at + 7200000]
    with database.begin() as db:
        db.add(Preference(key=holidays.KEY, value={"windows": [prior]}))

    def fetch(self, url, params):
        assert params["start"] <= at - 7 * holidays.DAY
        return httpx.Response(429, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "get", fetch)
    holidays.refresh()
    with database.begin() as db:
        value = db.get(Preference, holidays.KEY).value
        assert (
            value["error"] == 429
            and value["windows"] == [prior]
            and value["retry_at"] == at + holidays.DAY
        )


def test_watch_market_health_honors_only_confirmed_windows(database):
    from alerts.storage import Preference

    at = ms("2027-01-01T02:00")
    acct = SimpleNamespace(identity=DEMO, snapshot={})
    with database.begin() as db:
        db.add(Preference(key=holidays.KEY, value=dict(
            error=429, windows=[["EURUSD", at, at + 60000]], retry_at=at + holidays.DAY
        )))
        db.flush()
        info = holidays.market_health(db, acct, at)
        assert info["calendar"] == "limited"
        assert info["states"]["EURUSD"] == {"phase": "closed", "until": at + 60000}
        assert info["states"]["USDCAD"]["phase"] == "waiting"
        assert holidays.market_health(db, acct, at + 60000)["states"]["EURUSD"]["phase"] == "waiting"


def test_calendar_retry_after_and_backoff():
    import httpx

    at = ms("2027-01-01T00:00")
    for header in ("172800", "Sun, 03 Jan 2027 00:00:00 GMT"):
        response = httpx.Response(429, headers={"Retry-After": header}, request=httpx.Request("GET", holidays.URL))
        with pytest.raises(httpx.HTTPStatusError) as err:
            response.raise_for_status()
        assert holidays.retry_time(at, err.value, 429) == at + 2 * holidays.DAY
    assert holidays.retry_time(at, ValueError(), 500) == at + holidays.DAY // 4

def test_watch_halt_survives_quotes_until_broker_recovery(database):
    at = ms("2027-01-01T02:00")
    acct = SimpleNamespace(identity=DEMO, snapshot={
        "captured_at": at,
        "broker_halts": {"EURUSD": {"at": at - 10000}, "GBPUSD": {"at": at - 10000}},
        "quotes": {"EURUSD": {"observed_at": at}},
        "broker_sessions": {"observed_at": at, "states": {
            "EURUSD": {"phase": "open", "next_boundary": at + 3600000},
        }},
    })
    with database.begin() as db:
        assert holidays.market_health(db, acct, at)["states"]["EURUSD"] == {"phase": "halted", "until": None}
        assert holidays.market_health(db, acct, at)["states"]["GBPUSD"]["phase"] == "halted"
        acct.snapshot.pop("broker_halts")
        assert holidays.market_health(db, acct, at)["states"]["EURUSD"]["phase"] == "open"
