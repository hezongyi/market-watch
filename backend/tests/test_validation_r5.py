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
