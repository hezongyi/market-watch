from alerts.storage import Base
from alerts.trading import models as m
from alerts.trading import service
from alerts.trading.archive import Writer, number
from alerts.trading.archive_query import orders, realized_history
from alerts.trading.schemas import ArchiveQuery, EquityHistoryQuery
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


def setup_db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = Session(engine)
    account = m.Account(
        id="archive",
        identity={
            "environment": "archived",
            "login": "12",
            "broker": "",
            "server": "",
            "currency": "",
        },
        token_hash="secret",
        enabled=False,
        snapshot={"orders": []},
    )
    db.add(account)
    db.commit()
    return engine, db, account


def add(db, account, source, facts, locator):
    row, ev = Writer(db, account.id).add(source, locator, facts)
    db.add(ev)
    db.flush()
    return row


def test_archive_read_only_and_import_is_idempotent():
    engine, db, account = setup_db()
    row = add(
        db,
        account,
        "workbook",
        dict(
            ticket="7",
            kind="closed",
            side="buy",
            symbol="EURUSD",
            lots="0.01",
            opened="2020-01-02 10:00:00",
            ended="2020-01-03 10:00:00",
            open_price="1.1",
            close_price="1.2",
            profit="10",
        ),
        "row:3",
    )
    assert db.get(m.ArchiveOrder, row.id) is row
    assert db.scalar(select(m.ArchiveEvidence.id).where(m.ArchiveEvidence.locator == "row:3"))
    assert service.state(db, account)["identity"]["environment"] == "archived"
    assert service.state(db, account)["archive_first_year"] == 2020
    try:
        service.account(db, account.id, write=True)
        assert False
    except Exception as e:
        assert "read-only" in str(e)
    db.close()
    engine.dispose()


def test_archive_year_uses_earliest_opening_across_account_orders():
    engine, db, account = setup_db()
    assert service.state(db, account)["archive_first_year"] is None
    add(
        db,
        account,
        "workbook",
        dict(
            profit="0",
            ticket="new",
            kind="closed",
            symbol="EURUSD",
            opened="2020-12-31 10:00:00",
            ended="2021-01-03 10:00:00",
        ),
        "new",
    )
    add(
        db,
        account,
        "workbook",
        dict(
            profit="0",
            ticket="old",
            kind="closed",
            symbol="EURUSD",
            opened="2012-09-19 10:00:00",
            ended="2022-01-03 10:00:00",
        ),
        "old",
    )
    add(
        db,
        account,
        "statement",
        dict(ticket="cash", kind="cash", ended="2010-01-01 10:00:00", amount="100"),
        "cash",
    )
    assert service.state(db, account)["archive_first_year"] == 2012
    other = m.Account(
        id="other",
        identity={**account.identity, "login": "34"},
        token_hash="other",
        enabled=False,
        snapshot={"orders": []},
    )
    db.add(other)
    db.flush()
    add(
        db,
        other,
        "workbook",
        dict(
            profit="0", ticket="other", kind="closed", symbol="EURUSD", opened="2001-01-01 10:00:00"
        ),
        "other",
    )
    assert service.state(db, account)["archive_first_year"] == 2012
    assert service.state(db, other)["archive_first_year"] == 2001
    db.close()
    engine.dispose()


def test_statement_enriches_workbook_and_keeps_same_ticket_splits():
    engine, db, account = setup_db()
    base = dict(
        ticket="9",
        kind="closed",
        side="buy",
        symbol="EURUSD",
        lots="0.01",
        opened="2020-01-02 10:00:00",
        ended="2020-01-03 10:00:00",
        open_price="1.1",
        close_price="1.2",
        profit="10",
    )
    original = add(db, account, "workbook", base, "row:1")
    linked, ev = Writer(db, account.id).add(
        "statement", "line:1", {**base, "commission": "-1", "swap": "0", "tax": "0"}
    )
    db.add(ev)
    split, ev = Writer(db, account.id).add("workbook", "row:2", {**base, "profit": "9"})
    db.add(ev)
    db.flush()
    rows = list(db.scalars(select(m.ArchiveOrder)))
    assert len(rows) == 2
    assert linked.id == original.id
    assert split.id != original.id
    assert number("0.010000") == "0.01"
    db.close()
    engine.dispose()


def test_date_queries_include_positions_held_across_period_and_count_unknown():
    engine, db, account = setup_db()
    add(
        db,
        account,
        "workbook",
        dict(
            ticket="1",
            kind="closed",
            side="sell",
            symbol="EURUSD",
            lots="0.02",
            opened="2020-01-01 10:00:00",
            ended="2020-03-01 10:00:00",
            open_price="1.2",
            close_price="1.1",
            profit="10",
        ),
        "one",
    )
    result = orders(
        db,
        account,
        ArchiveQuery(account_id="archive", group="held", start="2020-02-01", end="2020-02-29"),
    )
    assert [x["ticket"] for x in result["items"]] == ["1"]
    assert result["unresolved_time_count"] == 0
    result = orders(
        db,
        account,
        ArchiveQuery(account_id="archive", group="closed", start="2020-02-01", end="2020-02-29"),
    )
    assert result["items"] == []
    db.close()
    engine.dispose()


def test_archived_realized_curve_has_cumulative_history_and_native_source():
    engine, db, account = setup_db()
    for ticket, day, value in [("1", "2020-01-02", "10"), ("2", "2020-02-02", "-3")]:
        add(
            db,
            account,
            "workbook",
            dict(
                ticket=ticket,
                kind="closed",
                side="buy",
                symbol="EURUSD",
                lots="1",
                opened=day + " 00:00:00",
                ended=day + " 01:00:00",
                open_price="1",
                close_price="1",
                profit=value,
            ),
            "row:" + ticket,
        )
    result = realized_history(
        db,
        account,
        EquityHistoryQuery(account_id="archive", period="30", year=2020, granularity="day"),
    )
    assert result["series"] == "realized_pl"
    assert result["items"][-1]["realized_pl"] == "7"
    assert result["fees"] == "source_pl"
    db.close()
    engine.dispose()


def test_capture_archives_initial_complete_snapshot_and_keeps_it_after_window_shrinks():
    from alerts.trading.archive import capture

    engine, db, account = setup_db()
    first = {
        "broker_online": True,
        "complete": True,
        "captured_at": 1700000000000,
        "orders": [
            {
                "ticket": "21",
                "symbol": "EURUSD",
                "order_type": "buy",
                "lots": "0.1",
                "open_price": "1.1",
                "sl": "1.0",
                "tp": "1.2",
                "status": "position",
                "broker_time": "2023-11-14 00:00:00",
            }
        ],
        "history": [
            {
                "ticket": "20",
                "symbol": "EURUSD",
                "order_type": "sell",
                "lots": "0.1",
                "open_price": "1.2",
                "close_price": "1.1",
                "sl": "1.3",
                "tp": "1.0",
                "status": "closed",
                "broker_time": "2023-11-14 00:00:00",
                "commission": "-1",
                "swap": "0",
                "profit": "10",
            }
        ],
        "cash_operations": [],
    }
    capture(db, account, first, {})
    db.flush()
    assert (
        db.scalar(select(m.ArchiveOrder).where(m.ArchiveOrder.ticket == "20")).facts["profit"]
        == "10"
    )
    capture(db, account, first, {})
    db.flush()
    count = db.scalar(select(__import__("sqlalchemy").func.count()).select_from(m.ArchiveOrder))
    assert count == 2
    capture(
        db,
        account,
        {**first, "captured_at": first["captured_at"] + 1000, "history": [], "orders": []},
        first,
    )
    db.flush()
    assert db.scalar(select(__import__("sqlalchemy").func.count()).select_from(m.ArchiveOrder)) == 2
    db.close()
    engine.dispose()


def test_trade_chart_uses_current_composite_instead_of_disabled_legacy_instrument():
    from alerts.storage import Instrument, MarketComposite
    from alerts.trading.archive_query import chart_facts

    engine, db, account = setup_db()
    account.identity = {**account.identity, "archive_timezone": "UTC"}
    row = add(
        db,
        account,
        "statement",
        dict(
            ticket="chart",
            kind="closed",
            symbol="EURUSD",
            opened="2020-01-02 10:00:00",
            ended="2020-01-03 10:00:00",
        ),
        "chart",
    )
    db.add(
        Instrument(
            id="EURUSD",
            label="EURUSD",
            source="dukascopy",
            symbol="eurusd",
            basis="bid",
            calendar="utc0",
            precision=5,
            enabled=False,
        )
    )
    db.add(
        Instrument(
            id="MC:current:EURUSD",
            label="EURUSD",
            source="composite",
            symbol="EURUSD",
            basis="bid",
            calendar="utc0",
            precision=5,
            enabled=False,
        )
    )
    composite = MarketComposite(
        id="a" * 64,
        instrument_id="MC:current:EURUSD",
        dataset_id="dataset",
        mapping_id="mapping",
        permission_scope="workspace:default",
        rules={},
        active_revision_id="revision",
    )
    db.add(composite)
    db.flush()
    assert chart_facts(db, account, row)["symbol"] == "MWC:" + composite.id
    assert chart_facts(db, account, row)["source"] == "composite"
    # Distinct same-symbol definitions require an explicit choice, never a
    # random source or silently falling back to a retired managed instrument.
    db.add(
        Instrument(
            id="MC:other:EURUSD",
            label="EURUSD",
            source="composite",
            symbol="EURUSD",
            basis="bid",
            calendar="utc0",
            precision=5,
            enabled=False,
        )
    )
    db.add(
        MarketComposite(
            id="b" * 64,
            instrument_id="MC:other:EURUSD",
            dataset_id="other",
            mapping_id="other",
            permission_scope="workspace:default",
            rules={},
            active_revision_id="other-revision",
        )
    )
    db.flush()
    assert "reason" in chart_facts(db, account, row)
    db.close()
    engine.dispose()


def test_history_symbols_follow_type_and_date_scope_without_pagination():
    from alerts.trading.archive_query import symbols

    engine, db, account = setup_db()
    other = m.Account(
        id="other",
        identity=account.identity,
        token_hash="other",
        enabled=False,
        snapshot={"orders": []},
    )
    db.add(other)
    db.flush()
    for i, (owner, kind, symbol) in enumerate(
        [
            (account, "closed", "EURUSD"),
            (account, "closed", "EURUSD"),
            (account, "cancelled", "USDCAD"),
            (account, "ended_pending", "USDCHF"),
            (account, "position", "GBPUSD"),
            (account, "cash", "CASH"),
            (account, "closed", ""),
            (other, "closed", "AUDUSD"),
        ]
    ):
        add(
            db,
            owner,
            "workbook",
            dict(
                ticket=str(i),
                kind=kind,
                symbol=symbol,
                profit="0",
                ended="2025-12-31 23:59:00" if symbol == "USDCAD" else "2026-01-01 10:00:00",
            ),
            str(i),
        )

    def options(**kw):
        return symbols(db, account, ArchiveQuery(account_id=account.id, **kw))["items"]

    assert options() == ["EURUSD"]
    assert options(group="pending_history") == ["USDCAD", "USDCHF"]
    assert options(group="pending_history", start="2026-01-01", end="2026-01-02") == ["USDCHF"]
    assert options(group="pending_history", end="2026-01-01") == ["USDCAD"]
    assert options(start="2027-01-01") == []
    assert options(symbol="AUDUSD", cursor="ignored", limit=1) == ["EURUSD"]
    assert options(group="cash") == []
    assert symbols(db, other, ArchiveQuery(account_id=other.id)) == {"items": ["AUDUSD"]}
    for group in ["closed", "pending_history"]:
        q = ArchiveQuery(account_id=account.id, group=group, start="2026-01-01", end="2026-01-02")
        assert symbols(db, account, q)["items"] == sorted(
            {row["symbol"] for row in orders(db, account, q)["items"] if row["symbol"]}
        )
    db.close()
    engine.dispose()
