from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

from alerts.trading import models as m
from alerts.trading import monthly
from test_trading_archive import add, setup_db


def ms(value):
    return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp() * 1000)


def reading(db, account, stamp, equity, observed=False):
    t = ms(stamp)
    db.add(
        m.EquityHour(
            account_id=account.id,
            hour=t,
            captured_at=t if observed else None,
            currency="USD",
            equity=str(equity),
            balance="10000",
            free_margin="1000",
        )
    )
    db.flush()


def test_year_selector_does_not_load_other_year_valuations(monkeypatch):
    from sqlalchemy import event

    engine, db, account = setup_db()
    for stamp in ("2018-01-01", "2024-12-31T23:30", "2025-02-01", "2026-01-01", "2026-07-01"):
        reading(db, account, stamp, 10000)
    db.expire_all()
    loaded = []
    event.listen(db, "loaded_as_persistent", lambda _, obj: loaded.append(obj.hour)
                 if isinstance(obj, m.EquityHour) else None)
    monkeypatch.setattr(monthly, "now_ms", lambda: ms("2026-12-12"))
    result = monthly.history(db, account, SimpleNamespace(year=2025))
    assert result["years"] == [2026, 2025, 2024, 2018]
    assert ms("2018-01-01") not in loaded and ms("2026-07-01") not in loaded
    assert ms("2024-12-31T23:30") in loaded
    db.close()
    engine.dispose()


def test_cross_month_equity_cash_fees_and_related_orders(monkeypatch):
    engine, db, account = setup_db()
    account.identity = {**account.identity, "currency": "USD", "archive_timezone": "UTC"}
    reading(db, account, "2025-01-01", 10000)
    reading(db, account, "2025-02-01", 11000)
    reading(db, account, "2025-03-01", 12400)
    # Profit includes explicit signed costs: 410 - 8 - 2 = 400.
    trade = add(
        db,
        account,
        "bridge",
        dict(
            ticket="1",
            kind="closed",
            symbol="EURUSD",
            side="buy",
            lots="0.02",
            opened="2025-01-08 10:00:00",
            ended="2025-02-18 10:00:00",
            profit="410",
            commission="-8",
            swap="-2",
        ),
        "one",
    )
    add(
        db,
        account,
        "bridge",
        dict(ticket="2", kind="cash", amount="2000", ended="2025-02-02 10:00:00"),
        "cash",
    )
    # Position observation of the closed ticket must not appear twice.
    add(
        db,
        account,
        "bridge",
        dict(
            ticket="1", kind="position", symbol="EURUSD", side="buy", opened="2025-01-08 10:00:00"
        ),
        "old",
    )
    monkeypatch.setattr(monthly, "now_ms", lambda: ms("2025-03-10"))
    result = monthly.history(db, account, SimpleNamespace(year=2025))
    assert Decimal(result["months"][0]["equity"]) == Decimal("1000")
    assert Decimal(result["months"][1]["equity"]) == Decimal("-600")
    assert Decimal(result["months"][0]["realized"]) == Decimal("0")
    assert Decimal(result["months"][1]["realized"]) == Decimal("400")
    assert result["months"][2]["equity"] is None  # No recent closing reading.
    assert result["months"][3]["future"]
    for month in (1, 2):
        page = monthly.orders(
            db, account, SimpleNamespace(year=2025, month=month, mode="equity", cursor=0, limit=1)
        )
        assert [r["id"] for r in page["items"]] == [trade.id]
    assert (
        monthly.orders(
            db, account, SimpleNamespace(year=2025, month=1, mode="realized", cursor=0, limit=1)
        )["items"]
        == []
    )
    db.close()
    engine.dispose()


def test_unknown_costs_original_pl_and_account_isolation(monkeypatch):
    engine, db, account = setup_db()
    add(
        db,
        account,
        "workbook",
        dict(ticket="1", kind="closed", symbol="EURUSD", ended="2018-02-01 10:00:00", profit="20"),
        "book",
    )
    monkeypatch.setattr(monthly, "now_ms", lambda: ms("2026-03-10"))
    result = monthly.history(db, account, SimpleNamespace(year=None))
    assert result["year"] == 2018
    assert Decimal(result["months"][1]["realized"]) == Decimal("20")
    assert result["months"][1]["source_pl"]
    assert result["time_basis"] == "broker_native"
    assert all(r["equity"] is None for r in result["months"])
    add(
        db,
        account,
        "bridge",
        dict(
            ticket="2",
            kind="closed",
            symbol="EURUSD",
            ended="2018-02-02 10:00:00",
            profit="10",
            swap="0",
        ),
        "missing-fee",
    )
    result = monthly.history(db, account, SimpleNamespace(year=2018))
    assert result["months"][1]["realized"] is None
    assert result["months"][1]["unknown_count"] == 1
    other = m.Account(
        id="other", identity=account.identity, token_hash="x", enabled=False, snapshot={}
    )
    db.add(other)
    db.flush()
    assert monthly.history(db, other, SimpleNamespace(year=2018))["months"][1]["realized"] is None
    db.close()
    engine.dispose()


def test_timezone_conversion_and_cash_ambiguity(monkeypatch):
    engine, db, account = setup_db()
    account.identity = {
        **account.identity,
        "currency": "USD",
        "archive_timezone": "Europe/Riga",
        "environment": "live",
    }
    add(
        db,
        account,
        "bridge",
        dict(
            ticket="1",
            kind="closed",
            symbol="EURUSD",
            ended="2025-02-01 01:00:00",
            profit="10",
            commission="0",
            swap="0",
        ),
        "zone",
    )
    monkeypatch.setattr(monthly, "now_ms", lambda: ms("2025-03-10"))
    result = monthly.history(db, account, SimpleNamespace(year=2025))
    assert Decimal(result["months"][0]["realized"]) == Decimal("10")  # Broker Feb 1 is UTC Jan 31.
    assert Decimal(result["months"][1]["realized"]) == Decimal("0")
    reading(db, account, "2025-01-01", 10000)
    reading(db, account, "2025-02-01", 11000)
    add(db, account, "bridge", dict(ticket="bad", kind="cash", amount="900", ended=None), "bad")
    assert monthly.history(db, account, SimpleNamespace(year=2025))["months"][0]["equity"] is None
    assert monthly.instant("2025-10-26 03:30:00", monthly.zone(account)) is None
    db.close()
    engine.dispose()


def test_current_month_keeps_last_reading_and_exact_capture_cash_edges(monkeypatch):
    engine, db, account = setup_db()
    account.identity = {**account.identity, "currency": "USD", "archive_timezone": "UTC"}
    account.snapshot = {"equity_risk": {"basis_ready": True}}
    reading(db, account, "2025-01-01", 10000, observed=True)
    reading(db, account, "2025-01-10", 11200, observed=True)
    add(
        db,
        account,
        "bridge",
        dict(ticket="left", kind="cash", amount="10000", ended="2025-01-01 00:00:00"),
        "left",
    )
    add(
        db,
        account,
        "bridge",
        dict(ticket="right", kind="cash", amount="1000", ended="2025-01-10 00:00:00"),
        "right",
    )
    monkeypatch.setattr(monthly, "now_ms", lambda: ms("2025-01-12"))
    item = monthly.history(db, account, SimpleNamespace(year=2025))["months"][0]
    assert Decimal(item["equity"]) == Decimal("200")
    assert item["as_of"] == ms("2025-01-10")
    db.close()
    engine.dispose()


def test_monthly_money_uses_fixed_supported_precision(monkeypatch):
    engine, db, account = setup_db()
    add(
        db,
        account,
        "workbook",
        dict(
            ticket="1",
            kind="closed",
            symbol="EURUSD",
            ended="2018-02-01 10:00:00",
            profit="1.0000000000000001",
        ),
        "precision",
    )
    monkeypatch.setattr(monthly, "now_ms", lambda: ms("2026-03-10"))
    result = monthly.history(db, account, SimpleNamespace(year=2018))
    assert result["months"][1]["realized"] == "1.0000000000"
    db.close()
    engine.dispose()
