from alerts.storage import Base
from alerts.trading import models as m
from alerts.trading import monthly, service
from alerts.trading.archive import Writer, number
from alerts.trading.archive_query import orders, pnl, realized_history
from alerts.trading.schemas import ArchiveQuery, EquityHistoryQuery, MonthlyQuery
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


def test_archive_pnl_uses_full_filtered_closed_history_and_preserves_source_pl():
    engine, db, account = setup_db()
    other = m.Account(
        id="other",
        identity={**account.identity, "login": "34"},
        token_hash="other",
        enabled=False,
        snapshot={"orders": []},
    )
    db.add(other)
    db.flush()
    rows = [
        (account, "bridge", dict(ticket="1", kind="closed", symbol="EURUSD", opened="2026-01-09 10:00:00", ended="2026-01-10 10:00:00", profit="10", commission="-1", swap="-1"), "pnl:1"),
        (account, "bridge", dict(ticket="2", kind="closed", symbol="EURUSD", opened="2026-01-10 10:00:00", ended="2026-01-11 10:00:00", profit="5", commission=None, swap="0"), "pnl:2"),
        (account, "bridge", dict(ticket="3", kind="closed", symbol="GBPUSD", opened="2026-01-11 10:00:00", ended="2026-01-12 10:00:00", profit="-3", commission="0", swap="0"), "pnl:3"),
        (account, "workbook", dict(ticket="4", kind="closed", symbol="AUDUSD", opened="2026-01-11 10:00:00", ended="2026-01-12 11:00:00", profit="4"), "pnl:4"),
        (account, "bridge", dict(ticket="5", kind="closed", symbol="EURUSD", opened="2025-12-01 10:00:00", ended="2025-12-02 10:00:00", profit="100", commission="0", swap="0"), "pnl:5"),
        (account, "bridge", dict(ticket="6", kind="closed", symbol="EURUSD", opened="2026-01-01 10:00:00", ended=None, profit="99", commission="0", swap="0"), "pnl:6"),
        (account, "bridge", dict(ticket="7", kind="cash", symbol="", ended="2026-01-12 12:00:00", amount="200"), "pnl:7"),
        (other, "bridge", dict(ticket="8", kind="closed", symbol="EURUSD", opened="2026-01-10 10:00:00", ended="2026-01-11 10:00:00", profit="900", commission="0", swap="0"), "pnl:8"),
        (account, "workbook", dict(ticket="9", kind="closed", symbol="CADJPY", opened="2026-01-12 10:00:00", ended="2026-01-13 10:00:00", profit=None), "pnl:9"),
    ]
    for owner, source, facts, locator in rows:
        add(db, owner, source, facts, locator)
    db.flush()

    totals = pnl(db, account, ArchiveQuery(account_id=account.id, start="2026-01-01", end="2026-02-01",
                                         limit=1), daily=True)
    assert totals["daily"] == {"2026-01-10": "8.0000000000", "2026-01-11": None,
                               "2026-01-12": None, "2026-01-13": None}
    filtered = pnl(db, account, ArchiveQuery(account_id=account.id, symbol="GBPUSD"), daily=True)
    assert filtered["daily"] == {"2026-01-12": "-3.0000000000"}
    result = pnl(
        db,
        account,
        ArchiveQuery(account_id=account.id, start="2026-01-01", end="2026-02-01"),
    )
    assert result == {
        "eligible": True,
        "group": "closed",
        "time_basis": "broker_native",
        "total": "9.0000000000",
        "gain": "12.0000000000",
        "loss": "-3.0000000000",
        "closed_count": 5,
        "unknown_count": 2,
        "source_pl_count": 1,
        "unresolved_time_count": 1,
        "items": [
            {"symbol": "EURUSD", "net": "8.0000000000", "closed_count": 2, "gain_count": 1, "loss_count": 0, "unknown_count": 1, "source_pl_count": 0},
            {"symbol": "AUDUSD", "net": "4.0000000000", "closed_count": 1, "gain_count": 1, "loss_count": 0, "unknown_count": 0, "source_pl_count": 1},
            {"symbol": "GBPUSD", "net": "-3.0000000000", "closed_count": 1, "gain_count": 0, "loss_count": 1, "unknown_count": 0, "source_pl_count": 0},
            {"symbol": "CADJPY", "net": "0.0000000000", "closed_count": 1, "gain_count": 0, "loss_count": 0, "unknown_count": 1, "source_pl_count": 0},
        ],
    }
    scoped = pnl(
        db,
        account,
        ArchiveQuery(account_id=account.id, symbol="eurusd", start="2026-01-01", end="2026-02-01"),
    )
    assert scoped["total"] == "8.0000000000"
    assert scoped["closed_count"] == 2 and scoped["unknown_count"] == 1
    assert scoped["unresolved_time_count"] == 1
    assert [item["symbol"] for item in scoped["items"]] == ["EURUSD"]
    for index in range(205):
        add(
            db,
            account,
            "bridge",
            dict(
                ticket=f"page-{index}",
                kind="closed",
                symbol="EURUSD",
                opened="2026-02-01 10:00:00",
                ended="2026-02-01 11:00:00",
                profit="1",
                commission="0",
                swap="0",
            ),
            f"pnl:page-{index}",
        )
    complete = pnl(db, account, ArchiveQuery(account_id=account.id, symbol="EURUSD"))
    assert complete["closed_count"] == 208  # Includes more than one 200-row API page.
    assert complete["total"] == "313.0000000000"
    assert pnl(db, account, ArchiveQuery(account_id=account.id, group="cash")) == {
        "eligible": False, "group": "cash", "time_basis": "broker_native"
    }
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


def test_combined_archive_scope_keeps_account_identity_and_sums_history():
    engine, db, first = setup_db()
    second = m.Account(
        id="archive-two",
        identity={**first.identity, "login": "34", "broker": "OANDA", "currency": "USD"},
        token_hash="other",
        enabled=False,
        snapshot={"orders": []},
    )
    first.identity = {**first.identity, "broker": "NORD", "currency": "USD"}
    db.add(second)
    db.flush()
    add(db, first, "bridge", dict(ticket="1", kind="closed", symbol="EURUSD",
        opened="2020-01-01 09:00:00", ended="2020-01-02 09:00:00", profit="10",
        commission="-1", swap="0"), "combined:first")
    add(db, second, "bridge", dict(ticket="2", kind="closed", symbol="XAUUSD",
        opened="2020-01-01 09:00:00", ended="2020-01-02 09:00:00", profit="5",
        commission="0", swap="0"), "combined:second")
    db.flush()

    scope = [first, second]
    query = ArchiveQuery(account_id=first.id, group="closed")
    rows = orders(db, scope, query)["items"]
    assert {(row["account_source"]["broker"], row["account_source"]["login"]) for row in rows} == {
        ("OANDA", "34"), ("NORD", "12")
    }
    first_page = orders(db, scope, ArchiveQuery(account_id=first.id, group="closed", limit=1))
    second_page = orders(db, scope, ArchiveQuery(account_id=first.id, group="closed", limit=1,
        cursor=first_page["next_cursor"]))
    assert first_page["items"][0]["account_id"] != second_page["items"][0]["account_id"]
    total = pnl(db, scope, query, daily=True)
    assert total["total"] == "14.0000000000"
    assert total["daily"] == {"2020-01-02": "14.0000000000"}

    curve = realized_history(db, scope, EquityHistoryQuery(account_id=first.id,
        period="30", year=2020, granularity="day"))
    assert curve["items"][-1]["realized_pl"] == "15"
    monthly_result = monthly.archived_history(db, scope, MonthlyQuery(account_id=first.id, year=2020))
    assert monthly_result["months"][0]["realized"] == "14.0000000000"
    assert monthly_result["currency"] == "USD"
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
    assert len(chart_facts(db, account, row)["options"]) == 2
    assert chart_facts(db, account, row, replay_source="b"*64)["revision_id"] == "other-revision"
    assert "symbol" not in chart_facts(db, account, row, replay_source="z"*64)
    account.identity = {}
    assert chart_facts(db, account, row)["needs_zone"]
    assert "symbol" not in chart_facts(db, account, row, (), composite.id, "invalid")
    assert chart_facts(db, account, row, (), composite.id, "UTC")["timezone"] == "UTC"
    row.opened = "2020-10-25 03:30:00"
    row.ended = "2020-10-25 05:30:00"
    assert "symbol" not in chart_facts(db, account, row, (), composite.id, "Europe/Riga")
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


def test_replay_reads_execution_revision_and_ignores_management():
    from types import SimpleNamespace as Record

    from alerts.trading.archive_query import _entry_sources

    acct, row = Record(id="account"), Record(symbol="EURUSD")
    ref = Record(relation="opened_by_plan", plan_id="plan", step_id="entry", evidence_id="event")
    source = {"composite_id": "chart", "revision_id": "old"}
    objects = {
        (m.Event, "event"): Record(account_id=acct.id, command_id="command"),
        (m.Command, "command"): Record(account_id=acct.id, plan_id="plan", step_id="entry",
                                        version=2, payload={"action": "open", "symbol": row.symbol}),
        (m.Revision, ("plan", 2)): Record(spec={"steps": [{"id": "entry", "condition": {"signal": source}}]}),
    }
    db = Record(get=lambda model, key: objects.get((model, key)))
    assert _entry_sources(db, acct, row, [ref]) == {("chart", "old")}
    assert not _entry_sources(db, acct, Record(symbol="USDCAD"), [ref])
    ref.relation = "managed_by_plan"
    assert not _entry_sources(db, acct, row, [ref])


def test_replay_duka_us_clock_and_verified_evidence():
    from datetime import datetime

    from alerts.trading.replay_clock import event_ms, observed_clock, replay_ms, replay_zone
    acct = dict(broker="Dukascopy Bank SA", environment="demo", server="Dukascopy-DEMO-1")
    zone = replay_zone(acct)
    assert replay_zone({**acct, "server": "unknown"}) is None
    assert replay_zone({**acct, "archive_timezone": "Europe/Riga"}) == "Europe/Riga"
    for date, offset in [("2026-03-16", 3), ("2026-12-22", 2), ("2026-07-14", 3)]:
        expected = int(datetime.fromisoformat(date+"T10:00:00+00:00").timestamp()*1000)
        assert replay_ms(f"{date} {10+offset}:00:00", zone) == expected
    assert replay_ms("2026-03-08 09:30:00", zone) is None
    assert replay_ms("2026-11-01 08:30:00", zone) is None
    facts = dict(opened="2026-12-01 12:00:00", ended="2026-12-23 12:00:00")
    now = replay_ms("2026-12-23 10:00:03", "UTC")
    snapshot = dict(captured_at=now, broker_clock=now//1000+7200)
    facts["replay_clock"] = observed_clock(snapshot, facts)
    assert set(facts["replay_clock"]) == {"ended"}
    assert event_ms(facts, "ended", None) == now-3000
    assert not observed_clock({**snapshot, "broker_clock": now//1000+7160}, facts)


def test_replay_keeps_raw_bridge_evidence_and_pins_open_and_close():
    from alerts.trading.archive import capture
    from alerts.trading.replay_clock import replay_ms, replay_zone
    assert replay_zone({"archive_timezone": "bad"}, "UTC") == "UTC"
    engine, db, account = setup_db()
    order = dict(ticket="31", symbol="EURUSD", order_type="sell", lots="0.1",
                 open_price="1.2", status="position", broker_time="2026-12-22 10:00:00")
    now = replay_ms("2026-12-22 08:00:03", "UTC")
    first = dict(broker_online=True, complete=True, captured_at=now, broker_clock=now//1000+7200,
                 orders=[order], history=[])
    capture(db, account, first, {})
    closed = dict(order, open_time=order["broker_time"], status="closed", close_price="1.1",
                  close_time="2026-12-22 11:00:00")
    capture(db, account, dict(first, orders=[], history=[closed], captured_at=now+3600000,
                              broker_clock=first["broker_clock"]+3600), first)
    db.flush()
    archive = db.scalar(select(m.ArchiveOrder).where(m.ArchiveOrder.kind=="closed"))
    clock = archive.facts["replay_clock"]
    assert clock["opened"]["utc_ms"] == now-3000
    assert clock["ended"]["utc_ms"] == now+3597000
    assert all("replay_clock" not in ev.facts for ev in db.scalars(select(m.ArchiveEvidence)))
    db.close()
    engine.dispose()
