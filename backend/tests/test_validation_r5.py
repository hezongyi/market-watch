from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.simulation import closed_market, jobs
from alerts.simulation.example import HOUR, START, validation_fixture
from alerts.simulation.sandbox import execute
from alerts.simulation.verdict import QUICK
from alerts.trading import schemas


def test_weekend_validation_and_missing_hour(monkeypatch):
    from datetime import UTC, datetime

    end = int(datetime(2026, 10, 9, 21, tzinfo=UTC).timestamp() * 1000)
    data = validation_fixture(False)
    data["at"] = end + 5 * HOUR
    data["check"] = dict(symbol="USDCAD", market_open=False)
    data["contract"]["symbol"] = "USDCAD"
    for step in data["spec"]["steps"]:
        step["intent"]["symbol"] = "USDCAD"
    for row in data["bars"]:
        row["start"] += end - START
        row["end"] += end - START
    for point in data["spec"]["steps"][0]["condition"]["signal"]["points"]:
        point["start"] += end - START
    data["quote"]["observed_at"] = end - 60000
    spec = schemas.PlanSpec.model_validate(data["spec"])
    signal = spec.steps[0].condition.signal
    monkeypatch.setattr(
        closed_market.managed_exit,
        "scheduled_bars",
        lambda db, src, a, b: ((t, t + HOUR) for t in range(a, b, HOUR)),
    )

    monkeypatch.setattr(closed_market.managed_exit, "bound_calendar", lambda *_: lambda t: True)

    def proof(rows):
        return closed_market.window(
            None,
            SimpleNamespace(identity={}, snapshot={}),
            signal,
            rows,
            data["quote"],
            data["check"],
            data["at"],
        )

    data["closed_interval"] = proof(data["bars"])
    assert data["closed_interval"] == [end, end + 48 * HOUR]
    report = execute(dict(action="quick", frozen=data))
    assert [c["code"] for c in report["cases"]] == list(QUICK)
    assert report["verdict"] == "passed", [(c["code"], c["reason"]) for c in report["cases"]]
    with pytest.raises(CapabilityError, match="等待最新收盘"):
        proof(data["bars"][:-1])
    assert data["check"]["missing_period"] == [end - HOUR, end]
    data["quote"]["observed_at"] -= HOUR
    with pytest.raises(CapabilityError, match="双边报价"):
        proof(data["bars"])


@pytest.mark.parametrize("mode", ["fault", "account"])
def test_developer_modes_cannot_be_triggered_by_mobile(mode):
    with pytest.raises(CapabilityError, match="开发工具"):
        jobs.submit(jobs.MOBILE, SimpleNamespace(mode=mode))


def test_missing_bar_only_counts_applicable_checks():
    from alerts.simulation.verdict import exclusions, missing_report

    spec = dict(steps=[dict(intent=dict(lots="0.01"))], entry_policy=dict(parts=1))
    skipped = exclusions(spec, None, dict(watch_reliable=True, positions=1))
    report = missing_report(QUICK, dict(missing=["缺柱"], excluded=skipped))
    assert report["applicable"] == report["counts"]["unknown"] == 1
    assert [c["code"] for c in report["cases"] if c["outcome"] == "unknown"] == ["Q04"]


def test_recovery_does_not_change_order_evidence():
    from alerts.trading import models as m
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine("sqlite://")
    for table in (m.Command, m.Event):
        table.__table__.create(engine)
    with Session(engine) as db:
        acct = SimpleNamespace(id="test", snapshot={"captured_at": 200})
        row = SimpleNamespace(id="plan")
        facts = {table.__tablename__: [] for table in (m.Command, m.Assignment, m.PlanControl)}
        data = dict(at=201, current=dict(facts=facts))
        event = m.Event(
            account_id=acct.id,
            plan_id=row.id,
            source_key="test",
            kind="workflow_recovered",
            observed_at=150,
            payload={},
        )
        db.add(event)
        assert closed_market.stable(db, acct, row, data, 100)
        event.kind = "workflow_issue"
        db.flush()
        assert not closed_market.stable(db, acct, row, data, 100)
        data["check"] = {"snapshot_simulation": True}
        assert closed_market.stable(db, acct, row, data, 100)
        event.kind = "command_confirmed"
        assert not closed_market.stable(db, acct, row, data, 100)


def test_broker_quote_precedes_trading(monkeypatch):
    data = validation_fixture(False)
    signal = schemas.PlanSpec.model_validate(data["spec"]).steps[0].condition.signal
    check = dict(symbol="EURUSD", market_open=True)
    acct = SimpleNamespace(identity={}, snapshot=dict(broker_sessions={"test": True}))
    monkeypatch.setattr(closed_market.managed_exit, "bound_calendar", lambda *_: lambda t: True)
    monkeypatch.setattr(
        closed_market,
        "schedule",
        lambda identity, session, symbol, t, **kw: dict(trade=t >= START + 300000, quote=True),
    )
    closed_market.window(None, acct, signal, data["bars"], dict(observed_at=START), check, START)
    assert check["simulated_open"] == START + 300000
    acct.snapshot["broker_halts"] = {"EURUSD": True}
    with pytest.raises(CapabilityError, match="无法确认"):
        closed_market.window(
            None, acct, signal, data["bars"], dict(observed_at=START), check, START
        )


def test_position_only_version_keeps_verified_ticket_targets():
    from alerts.simulation.verdict import exclusions, missing_report

    spec = dict(steps=[dict(intent=dict(action="modify", sl_policy="entry_break_even_v1"))])
    workflow = dict(watch_reliable=True, positions=1, take_profit=1)
    report = missing_report(
        QUICK, dict(missing=["仅管理持仓"], excluded=exclusions(spec, None, workflow))
    )
    assert report["verdict"] == "unknown"
    assert [c["code"] for c in report["cases"] if c["outcome"] == "unknown"] == [
        "Q04",
        "Q05",
        "Q06",
    ]


def test_virtual_calendar_skips_weekend_but_keeps_weekday(monkeypatch):
    from unittest.mock import patch

    from alerts.config import settings
    from alerts.simulation.scenarios import scenario

    data = validation_fixture()
    for key in (
        "oms_watch_accounts",
        "oms_touch_accounts",
        "oms_trend_pending_accounts",
        "oms_ticket_terms",
    ):
        monkeypatch.setattr(settings, key, getattr(settings, key))
    with patch.object(settings, "database_url", "sqlite://"), scenario(data) as run:
        run.initialize()
        signal = schemas.PlanSpec.model_validate(run.spec).steps[0].condition.signal
        with run.factory.begin() as db:
            calendar = closed_market.managed_exit.bound_calendar(db, signal)
            assert calendar(START)
            assert not calendar(START + 4 * 24 * HOUR)
            assert calendar(START + 6 * 24 * HOUR)

            from alerts.trading.entry_signal import require_close_tail

            partial = dict(bar=dict(start=START - HOUR, end=START, complete=False))
            with pytest.raises(CapabilityError, match="尾分钟"):
                require_close_tail(db, signal, partial)
            run.tape.minutes.setdefault("EURUSD", {})[START - 60000] = dict(
                start=START - 60000, end=START, complete=True, source_confirmed=True
            )
            require_close_tail(db, signal, partial)
            run.tape.minutes["EURUSD"][START - 60000].pop("source_confirmed")
            with pytest.raises(CapabilityError, match="尾分钟"):
                require_close_tail(db, signal, partial)


@pytest.mark.parametrize("symbol", ["EURUSD", "USDCAD", "XAUUSD"])
def test_virtual_week_matches_dealer_including_maintenance(symbol):
    from zoneinfo import ZoneInfo

    from alerts.domain import Calendar, scheduled_open
    from alerts.simulation.example import dealer_closures
    from alerts.storage import instant

    spans = dealer_closures(symbol)
    for t in range(START, START + 7 * 24 * HOUR, 30 * 60000):
        local = instant(t).astimezone(ZoneInfo("America/New_York"))
        minute = local.weekday() * 1440 + local.hour * 60 + local.minute
        assert scheduled_open(instant(t), Calendar.NY17, gold=symbol == "XAUUSD") == (
            not any(s["start"] <= minute < s["end"] for s in spans)
        )


def test_snapshot_continuation_without_holiday_proof(monkeypatch):
    data = validation_fixture()
    signal = schemas.PlanSpec.model_validate(data["spec"]).steps[0].condition.signal
    end = data["bars"][-1]["end"]
    data["quote"]["observed_at"] = end - 62000
    data["at"] = end + 25 * HOUR
    data["check"] = dict(symbol="EURUSD", blockers=["QUOTE_STALE"])
    monkeypatch.setattr(
        closed_market.managed_exit,
        "scheduled_bars",
        lambda db, src, a, b: ((t, t + HOUR) for t in range(a, b, HOUR)),
    )

    def project(bars):
        return closed_market.snapshot_window(
            None, signal, bars, data["quote"], data["check"], data["at"], []
        )

    data["closed_interval"] = project(data["bars"])
    assert data["closed_interval"] == [end, data["at"]]
    assert data["check"]["snapshot_simulation"] and data["check"]["blockers"] == ["QUOTE_STALE"]
    assert data["quote"]["observed_at"] == end - 62000
    report = execute(dict(action="quick", frozen=data))
    assert report["verdict"] == "passed", [(c["code"], c["reason"]) for c in report["cases"]]
    for removed in (1, 2):
        with pytest.raises(CapabilityError, match="等待最新收盘"):
            project(data["bars"][:-removed])
        assert data["check"]["missing_period"][0] == end - removed * HOUR
    data["quote"]["observed_at"] = data["at"] + 1
    with pytest.raises(CapabilityError, match="时间"):
        project(data["bars"])


def test_fractional_tick_value_settles_each_ticket_with_valid_snapshot(monkeypatch):
    from decimal import Decimal

    from alerts.config import settings
    from alerts.simulation.scenarios import exercise, scenario

    for key in (
        "oms_watch_accounts",
        "oms_touch_accounts",
        "oms_trend_pending_accounts",
        "oms_ticket_terms",
    ):
        monkeypatch.setattr(settings, key, getattr(settings, key))
    monkeypatch.setattr(settings, "database_url", "sqlite://")
    data = validation_fixture()
    data["contract"]["tick_value"] = "0.7365891234"
    data["contract"]["margin_per_lot"] = "123.1234567891"
    with scenario(data) as run:
        before = Decimal(run.terminal.snapshot()["balance"])
        result = exercise(run, "Q04")
        assert result["outcome"] == "passed", result["reason"]
        snap = schemas.Snapshot.model_validate(run.terminal.snapshot())
        assert not snap.orders and len(snap.history) == 3
        assert Decimal(snap.balance) == before + sum(Decimal(o.profit) for o in snap.history)
