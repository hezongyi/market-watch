from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import bridge, equity, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.domain import check_intent, order_hash
from sqlalchemy import func, select
from test_trading_commands import account_id as account_id
from test_trading_commands import approved, intent, snapshot


def order(ticket="p", **changes):
    return dict({"ticket": ticket, "symbol": "EURUSD", "status": "position", "lots": "0.1",
                 "open_price": "1.1000", "sl": "1.0990", "tp": "0", "order_type": "buy",
                 "broker_time": "native"}, **changes)


def test_full_stop_scenario_and_unknown_quotes():
    snap = snapshot().model_dump()
    snap["orders"] = [order(), order("s", order_type="sell", sl="1.10210"),
                      order("l", status="pending", order_type="buy_limit", open_price="1.09", sl="1.08")]
    at = snap["captured_at"]
    # Long mark-to-bid -10, short mark-to-ask -20, unfilled pending -100.
    assert equity.scenario(snap, at) == (Decimal("9870"), None)
    snap["orders"] *= 100
    assert equity.scenario(snap, at)[0] == -3000
    snap["quotes"]["EURUSD"]["observed_at"] -= 20000
    assert equity.scenario(snap, at)[0] is None
    snap["orders"] = [order("external", symbol="GBPUSD", valuation={
        "tick_size": "0.00001", "tick_value": "1", "bid": "1.1", "ask": "1.1001", "observed_at": at})]
    assert equity.scenario(snap, at)[0] == 9990
    snap["orders"][0]["sl"] = "0"
    assert "缺少止损" in equity.scenario(snap, at)[1]


def observe(db, acct, amount, at, **extra):
    balance = 10000 + sum(Decimal(op["amount"]) for op in extra.get("cash_operations") or [])
    snap = {**snapshot().model_dump(), "captured_at": at, "equity": amount, "balance": str(balance), **extra}
    snap["quotes"]["EURUSD"]["observed_at"] = at
    equity.observe(db, acct, snap)
    acct.snapshot = snap
    db.flush()
    return equity.view(acct, at)


@pytest.mark.parametrize("pct,band", [("0","normal"),("-5","watch"),("-9.99","watch"),("-10","warning"),
                                       ("-15","warning"),("-15.00001","limit")])
def test_exact_bands(pct, band):
    assert equity.band(Decimal(pct)) == band


def test_hour_peak_cash_and_manual_latch(database, account_id):
    at = now_ms()
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.enabled = False
        observe(db, acct, "10000", at - 4000)
        assert Decimal(observe(db, acct, "9000", at - 3000)["percent"]) == -10
        cash = [{"ticket": "withdraw", "broker_time": at//1000, "amount": "-5000"}]
        r = observe(db, acct, "4000", at - 2000, cash_operations=cash)
        assert abs(Decimal(r["percent"]) + 10) < Decimal("1e-20") and not r["paused"]
        assert r["peak"] == "10000"
        pause = observe(db, acct, "3500", at-1000, cash_operations=cash)
        assert pause["paused"]
        request = s.ResumeEquity(account_id=acct.id, paused_at=pause["paused_at"], idempotency_key="resume")
        with pytest.raises(CapabilityError):
            equity.resume(db, acct, request)
        assert observe(db, acct, "4500", at, cash_operations=cash)["paused"]
    with database.begin() as db:
        acct = service.account(db, account_id)
        assert not equity.resume(db, acct, request)["paused"]
        assert not acct.enabled
        assert db.scalar(select(func.count()).select_from(m.Event).where(m.Event.kind=="equity_entries_paused")) == 1
        rows = equity.history(db, acct, s.EquityHistoryQuery(account_id=acct.id))["items"]
        assert rows[-1]["captured_at"] and rows[-1]["currency"] == "USD"
        assert len(rows) in (1, 2)


def test_offline_placeholder_is_repaired_and_legacy_flow_is_unknown(database, account_id):
    with database.begin() as db:
        a = service.account(db, account_id)
        at = now_ms()
        equity.record_hour(db, a, at)
        db.flush()
        risk = observe(db, a, "10000", at, cash_operations=None)
        assert risk["percent"] is None and not risk["paused"]
        r = observe(db, a, "8000", at, cash_operations=None)
        assert not r["paused"]
        assert db.get(m.EquityHour, (a.id, at//equity.HOUR*equity.HOUR)).real_equity == "10000"
        with pytest.raises(CapabilityError, match="流水"):
            check_intent(a, intent(), at, risk_limit="400")
        assert Decimal(observe(db, a, "8000", at)["percent"]) == 0


def test_dispatch_rechecks_drawdown_and_preserves_exits(database, account_id):
    with database.begin() as db:
        a = service.account(db, account_id)
        q = approved(db, a)
        service.submit_command(db, a, q)
        at = now_ms()
        observe(db, a, "10000", at)
        observe(db, a, "8500", at)
        assert bridge.dispatch(db, a, 1) is None
        assert db.scalar(select(m.Command)).result["code"] == "EQUITY_LIMIT"
        o = order(sl="1.09800")
        observe(db, a, "8400", at, orders=[o, order("unprotected", sl="0")])
        for action, fields in (("modify", {"sl":"1.09900"}), ("close", {"lots":"0.1"})):
            payload = {k:v for k,v in intent().items() if k in {"symbol","rule_version","max_loss_usd","max_deviation","max_spread"}}
            payload.update(action=action, ticket=o["ticket"], expected_order_hash=order_hash(o), **fields)
            check_intent(a, payload, now_ms(), risk_limit="400")


def test_year_boundary_keeps_pause_per_account(database, account_id):
    with database.begin() as db:
        a = service.account(db, account_id)
        at = 1798732799000  # Just before 2027 in UTC+8.
        observe(db, a, "10000", at-1000)
        req = observe(db, a, "8000", at)
        assert req["paused"]
        risk = observe(db, a, "8000", at+1000)
        assert risk["year"] == 2027 and risk["paused"] and Decimal(risk["percent"]) == 0
        b = m.Account(identity=a.identity, token_hash=bridge.digest_token("separate"))
        db.add(b)
        db.flush()
        assert not observe(db, b, "100", at+1000)["paused"]
        assert len(list(db.scalars(select(m.EquityYear)))) == 3


def test_selected_reference_is_persistent_cash_adjusted_and_does_not_clear_pause(database, account_id, monkeypatch):
    end_2026 = 1798732799000
    at = end_2026 + 2000
    monkeypatch.setattr(equity, "now_ms", lambda: at)
    with database.begin() as db:
        a = service.account(db, account_id)
        observe(db, a, "10000", end_2026)
        assert observe(db, a, "8400", at)["year"] == 2027
        change = s.EquityReference(account_id=a.id, year=2026, expected_year=None, idempotency_key="reference")
        risk = service.idempotent(db, a, change, equity.set_year)
        assert risk["paused"] and risk["year"] == 2026 and Decimal(risk["percent"]) == -16
    with database.begin() as db:
        a = service.account(db, account_id)
        # 4,200 deposited at unchanged markets. Historical benchmark must scale too.
        cash = [{"ticket":"deposit", "amount":"4200", "broker_time":snapshot().broker_clock+1}]
        risk = observe(db, a, "12600", at, cash_operations=cash)
        assert risk["year"] == 2026 and Decimal(risk["percent"]) == -16 and risk["peak"] == "10000"
        change = s.EquityReference(account_id=a.id, year=None, expected_year=2026, idempotency_key="auto")
        assert equity.set_year(db, a, change)["paused"]
        with pytest.raises(CapabilityError, match="参考年度已变更"):
            equity.set_year(db, a, change)


@pytest.mark.parametrize("amount", [5000, -5000])
def test_balance_before_cash_receipt_does_not_move_the_peak(database, account_id, amount):
    with database.begin() as db:
        acct = service.account(db, account_id)
        at = now_ms()
        observe(db, acct, "10000", at)
        value = str(10000 + amount)
        pending = observe(db, acct, value, at, balance=value)
        assert pending["percent"] is None and pending["peak"] == "10000" and not pending["paused"]
        cash = [{"ticket":"cash", "amount":str(amount), "broker_time":at//1000}]
        final = observe(db, acct, value, at, cash_operations=cash)
        assert Decimal(final["percent"]) == 0 and not final["paused"]


def test_cash_scaling_at_exact_limit_keeps_entries_unlatched(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        at = now_ms()
        observe(db, acct, "10000", at)
        observe(db, acct, "8500", at)
        cash = [{"ticket":"cash", "amount":"1500", "broker_time":at//1000}]
        risk = observe(db, acct, "10000", at, cash_operations=cash)
        assert Decimal(risk["percent"]) == -15 and not risk["paused"]


def test_daily_history_uses_utc_and_keeps_estimates_out_of_the_risk_baseline(database, account_id, monkeypatch):
    from datetime import datetime, timezone

    boundary = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    monkeypatch.setattr(equity, "now_ms", lambda: boundary + equity.DAY + equity.HOUR)
    with database.begin() as db:
        acct = service.account(db, account_id)
        for hour, captured_at, value in [
            (boundary - equity.DAY, None, "9000"),
            (boundary, None, "9200"),
            (boundary + equity.HOUR, boundary + equity.HOUR + 1, "9300"),
            (boundary + equity.HOUR * 2, boundary + equity.HOUR * 2 + 1, "9400"),
            (boundary + equity.HOUR * 3, None, None),
            (boundary + equity.DAY, None, None),
        ]:
            db.add(m.EquityHour(account_id=acct.id, hour=hour, captured_at=captured_at,
                                currency="USD", equity=value))
        db.flush()
        query = s.EquityHistoryQuery(account_id=acct.id, granularity="day")
        result = equity.history(db, acct, query)
        assert result["years"] == [2026, 2025]
        rows = result["items"]
        assert [(r["day"], r["source"], r["equity"]) for r in rows] == [
            (boundary - 2 * equity.DAY, "estimated", "9000"),
            (boundary - equity.DAY, "estimated", "9200"),
            (boundary, "observed", "9400"),
        ]
        assert rows[-1]["as_of"] == boundary + 2 * equity.HOUR + 1 and rows[-1]["real_equity"] is None
        annual = equity.history(db, acct, query.model_copy(update={"period": "year", "year": 2025}))
        assert [r["equity"] for r in annual["items"]] == ["9000", "9200"]
        assert annual["annual"] is None
        hourly = equity.history(db, acct, s.EquityHistoryQuery(account_id=acct.id))
        assert hourly["years"] == []
        assert [r["equity"] for r in hourly["items"]][-4:] == ["9300", "9400", None, None]
        assert all("source" not in row for row in hourly["items"])


@pytest.mark.parametrize(("period", "expected"), [("3m", "2024-05-31"), ("6m", "2024-02-29")])
def test_daily_rolling_calendar_months(database, account_id, monkeypatch, period, expected):
    from datetime import datetime, timezone

    at = datetime(2024, 8, 31, 13, tzinfo=timezone.utc)
    monkeypatch.setattr(equity, "now_ms", lambda: int(at.timestamp() * 1000))
    with database.begin() as db:
        acct = service.account(db, account_id)
        result = equity.history(db, acct, s.EquityHistoryQuery(account_id=acct.id, granularity="day", period=period))
        assert datetime.fromtimestamp(result["start"] / 1000, timezone.utc).date().isoformat() == expected
