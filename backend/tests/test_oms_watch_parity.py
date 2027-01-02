"""Account policy and OMS lifecycle with isolated, synthetic EURUSD quotes only."""

from datetime import datetime
from decimal import Decimal

import pytest
from alerts import storage as st
from alerts.capabilities.context import CapabilityError
from alerts.config import settings
from alerts.simulation.example import ACCOUNT, HOUR, example, seed, start
from alerts.simulation.market import Tape, synthetic_snapshot
from alerts.simulation.minute_model import advance, mark
from alerts.simulation.playback import load_prefix
from alerts.simulation.runtime import Runtime
from alerts.simulation.terminal import VirtualTerminal
from alerts.trading import entry_preparation, service, touch, workflow_actions
from alerts.trading import models as m
from alerts.trading.managed_exit import historical_break
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


def at(value):
    return int(datetime.fromisoformat(value + "+08:00").timestamp() * 1000)


def bar(t, value="1.10000"):
    return dict(
        start=t,
        end=t + 60000,
        open=value,
        high=value,
        low=value,
        close=value,
        complete=True,
        source_confirmed=True,
    )


class TestDealerView:
    """Check the outgoing identity, then map to the in-memory demo-only test dealer."""

    __test__ = False

    def __init__(self, tape, env):
        self.dealer = VirtualTerminal(tape, synthetic_snapshot(tape, practice=True))
        self.env = env
        self.match = self.dealer.match

    def snapshot(self):
        snap = self.dealer.snapshot()
        snap["identity"] = dict(snap["identity"], environment=self.env)
        return snap

    def execute(self, frame):
        assert frame["identity"] == self.snapshot()["identity"]
        return self.dealer.execute(dict(frame, identity=self.dealer.snapshot()["identity"]))


@pytest.fixture
def setup_watch(monkeypatch):
    # scenario() requires an in-memory sandbox and replaces the account terms.
    monkeypatch.setattr(settings, "database_url", "sqlite://")
    monkeypatch.setattr(settings, "oms_ticket_terms", settings.oms_ticket_terms)
    for key in ("oms_watch_accounts", "oms_touch_accounts", "oms_trend_pending_accounts"):
        monkeypatch.setattr(settings, key, frozenset({ACCOUNT}))
    tape = Tape(0)
    clock = st._simulation_clock.set(tape)
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    st.bootstrap(engine)
    factory = sessionmaker(engine, expire_on_commit=False, info=tape.session_info())
    local = st._local_session.set(factory)
    first, last = at("2026-12-25T06:00"), at("2026-12-28T14:00")
    minutes = [
        bar(i) for left in (first, last - 8 * HOUR) for i in range(left, left + 8 * HOUR, 60000)
    ]
    load_prefix(tape, dict(symbol="EURUSD", at=last, bars=minutes))
    mark(tape, Decimal("1.10000"))
    plan = example(False)
    plan["steps"][0]["condition"]["signal"].update(
        timeframe="H4",
        points=[dict(start=first + n * HOUR, field="price", price="1.09800") for n in (0, 4)],
    )
    runtime = object.__new__(Runtime)
    runtime.factory, runtime.tape, runtime.practice = factory, tape, {}

    def setup(env):
        runtime.terminal = TestDealerView(tape, env)
        with factory.begin() as db:
            seed(db, runtime.terminal.snapshot(), first=first, at=last)
        return runtime, plan

    try:
        yield setup
    finally:
        if hasattr(runtime, "terminal"):
            runtime.terminal.dealer.close()
        st._local_session.reset(local)
        st._simulation_clock.reset(clock)
        engine.dispose()


@pytest.mark.parametrize("mode", ["demo", "live", "practice"])
def test_watch_parity(setup_watch, mode):
    rt, spec = setup_watch("demo" if mode == "practice" else mode)
    if mode == "practice":
        from alerts.trading.market_inputs import HistoryPolicy

        rt.tape.allow_gaps = True
        rt.factory.configure(info=rt.tape.session_info(HistoryPolicy.ESTIMATE))
    with rt.factory.begin() as db:
        pid = start(db, spec)
        prep = entry_preparation.prepared(db, db.get(m.Plan, pid))
        if mode != "practice":
            assert prep.value["history_gaps"] == [[at("2026-12-25T14:00"), at("2026-12-28T06:00")]]
    rt.pump()
    orders = rt.terminal.snapshot()["orders"]
    assert len(orders) == 3 and all(
        x["lots"] == "0.01" and x["status"] == "pending" for x in orders
    )
    for bid in ("1.09800", "1.09550", "1.09190"):
        _, blocked = advance(
            rt, dict(symbol="EURUSD", at=rt.tape.at + 60000, bars=[bar(rt.tape.at, bid)])
        )
        assert not blocked
        if bid == "1.09550":
            orders = rt.terminal.snapshot()["orders"]
            assert len(orders) == 3 and all(x["sl"] == x["open_price"] for x in orders)
    assert len(rt.terminal.snapshot()["history"]) == 3 and not rt.terminal.snapshot()["orders"]
    with rt.factory.begin() as db:
        assert db.get(m.Plan, pid).state == "completed"


@pytest.mark.parametrize(
    "flag", ["oms_watch_accounts", "oms_touch_accounts", "oms_trend_pending_accounts"]
)
def test_revocation_before_dispatch(setup_watch, monkeypatch, flag):
    rt, spec = setup_watch("live")
    with rt.factory.begin() as db:
        start(db, spec)
        monkeypatch.setattr(settings, flag, frozenset())
        assert not touch.enabled(service.account(db, ACCOUNT))
    assert not rt.pump()
    assert not rt.terminal.snapshot()["orders"]


def test_execution_off(setup_watch):
    rt, spec = setup_watch("live")
    with rt.factory.begin() as db:
        acct = service.account(db, ACCOUNT)
        acct.enabled = False
        with pytest.raises(CapabilityError, match="交易已关闭"):
            workflow_actions.start(db, acct, None, type("Ctx", (), {"workflow": True})())
        assert not db.scalar(select(m.Command.id))


def test_weekend_dst():
    for start_at, end_at in [
        ("2026-03-07T06:00", "2026-03-09T05:00"),
        ("2026-10-31T05:00", "2026-11-02T06:00"),
    ]:
        assert historical_break(at(start_at), at(end_at)) == 0
        assert historical_break(at(start_at) - HOUR, at(end_at)) == 1


def test_editor_budget_and_changed_history(setup_watch):
    from alerts.trading import candle_stop, schemas, trend_pending

    rt, spec = setup_watch("demo")
    order = spec["steps"][0]["intent"]
    q = schemas.StopPreview(
        account_id=ACCOUNT,
        symbol="EURUSD",
        revision_id="rev",
        side="sell",
        fixed_sl=order["sl"],
        rolling=spec["steps"][0]["condition"]["signal"],
        sizing=dict(
            market=False,
            dynamic=False,
            parts=3,
            max_account_risk_usd="400",
            **{
                k: order[k]
                for k in ("price", "tp", "lots", "max_loss_usd", "max_deviation", "rule_version")
            },
        ),
    )
    with rt.factory.begin() as db:
        acct = service.account(db, ACCOUNT)
        preview = candle_stop.preview_stop(db, acct, q)
        assert preview.get("budget") and preview["trend"]["history_gaps"], preview
        pid = start(db, spec)
        plan = db.get(m.Plan, pid)
        grant = entry_preparation.prepared(db, plan)
        assert grant.value["history_gaps"] == preview["trend"]["history_gaps"]
        grant.value = {**grant.value, "history_gaps": []}
        _, approved = entry_preparation.latest(db, plan)
        with pytest.raises(CapabilityError, match="历史缺口已变化"):
            trend_pending.target(db, acct, plan, approved, approved.steps[0], rt.tape.at)
        assert not db.scalar(select(m.Command.id))


def test_recent_gap_not_eligible(setup_watch):
    rt, spec = setup_watch("live")
    with rt.factory.begin() as db:
        for t in range(rt.tape.at - 8 * HOUR, rt.tape.at - 4 * HOUR, 60000):
            del rt.tape.minutes["EURUSD"][t]
        with pytest.raises(CapabilityError, match="缺少交易柱"):
            start(db, spec)


def test_revoked_watch_does_not_enable_legacy_entry(setup_watch, monkeypatch):
    from alerts.trading.schemas import PlanSpec

    rt, spec = setup_watch("live")
    monkeypatch.setattr(settings, "oms_watch_accounts", frozenset())
    spec.pop("entry_policy")
    spec.update(
        management_end="fixed", entry_deadline=rt.tape.at + HOUR, expires_at=rt.tape.at + 24 * HOUR
    )
    with rt.factory.begin() as db:
        acct = service.account(db, ACCOUNT)
        legacy = PlanSpec.model_validate(spec)
        for draft in (True, False):
            with pytest.raises(CapabilityError, match="新版触价挂单"):
                touch.admit(acct, legacy, draft=draft)


def set_history(rt, history):
    from alerts.domain import Calendar, scheduled_open

    first, last = at("2026-12-25T06:00"), rt.tape.at
    rows = [
        bar(i)
        for i in range(first, last, 60000)
        if scheduled_open(st.instant(i), Calendar.NY17)
        and (
            history == "full"
            or i < first + 8 * HOUR
            or i >= last - (4 if history == "recent" else 8) * HOUR
        )
    ]
    rt.tape.minutes.clear()
    rt.tape._closed.clear()
    load_prefix(rt.tape, dict(symbol="EURUSD", at=last, bars=rows))


@pytest.mark.parametrize(
    "initial,current", [("full", "full"), ("gap", "gap"), ("gap", "full"), ("full", "gap")]
)
def test_current_approval_roundtrip(setup_watch, initial, current):
    from alerts.simulation.freeze import freeze, stamp
    from alerts.simulation.jobs import Request
    from alerts.simulation.scenarios import exercise, scenario
    from alerts.trading import schemas, trend_pending
    from fastapi.encoders import jsonable_encoder

    rt, spec = setup_watch("demo")
    spec["steps"][0]["condition"]["signal"]["points"][1]["price"] = "1.09795"
    set_history(rt, initial)
    with rt.factory.begin() as db:
        pid = start(db, spec)
    rt.pump()
    before = rt.terminal.snapshot()["orders"]
    assert len(before) == 3
    set_history(rt, current)
    with rt.factory.begin() as db:
        acct = service.account(db, ACCOUNT)
        approved = entry_preparation.prepared(db, db.get(m.Plan, pid)).value["history_gaps"]
        request = Request(
            account_id=ACCOUNT,
            plan_id=pid,
            version=1,
            snapshot=stamp(acct),
            origin="current",
            idempotency_key="current",
        )
        frozen = jsonable_encoder(freeze(db, acct, request))
    assert not frozen["missing"]
    assert (frozen["check"]["history_gaps"] == approved) == (initial == current)
    with scenario(frozen) as copy:
        copy.initialize(pump=False)
        with copy.factory.begin() as db:
            row = db.get(m.Plan, pid)
            assert entry_preparation.prepared(db, row).value["history_gaps"] == approved
            plan = schemas.PlanSpec.model_validate(db.get(m.Revision, (pid, 1)).spec)
            args = db, service.account(db, ACCOUNT), row, plan, plan.steps[0], copy.tape.at
            if initial == current:
                assert trend_pending.target(*args)[0]["price"] == (
                    "1.09760" if initial == "full" else "1.09780"
                )
            else:
                with pytest.raises(CapabilityError, match="历史缺口已变化"):
                    trend_pending.target(*args)
        copy.record()
        result = exercise(copy, "Q02")
        assert result["outcome"] == ("passed" if initial == current else "unknown"), result[
            "reason"
        ]
        if initial != current:
            assert "重新审阅" in result["reason"]
            assert not any(frame["actions"] for frame in copy.trace)
    assert rt.terminal.snapshot()["orders"] == before
    with rt.factory.begin() as db:
        assert db.query(m.Command).count() == 3


@pytest.mark.parametrize(
    "value", [None, {}, [[True, 2]], [[2, 1]], [[2, 5], [4, 7]], [[2, 9]], [[1, 2]] * 9]
)
def test_invalid_approval_history(value):
    from alerts.trading.execution_inputs import ApprovedHistory

    with pytest.raises(ValueError):
        ApprovedHistory.read(dict(history_gaps=value, started_at=8))


def test_legacy_and_empty_approval_are_distinct():
    from alerts.trading.execution_inputs import HISTORY_CHANGED, HISTORY_MISSING, ApprovedHistory

    legacy = ApprovedHistory.read({})
    assert not legacy.bound and legacy.fields() == {}
    assert legacy.issue([], required=True) == HISTORY_MISSING
    assert legacy.issue([]) is None
    signed = ApprovedHistory.read({"history_gaps": []})
    assert signed.bound and signed.issue([]) is None
    assert signed.issue([[1, 2]]) == HISTORY_CHANGED
    raw = dict(history_gaps=[[1, 2]], started_at=3)
    stored = ApprovedHistory.read(raw)
    raw["history_gaps"][0][0] = 0
    stored.fields()["history_gaps"].clear()
    assert stored.issue([[1, 2]]) is None


def test_legacy_frozen_validation_cannot_claim_signed_watch():
    from alerts.simulation.current import rolling_issue
    from alerts.trading.execution_inputs import HISTORY_MISSING

    value = dict(watch_v1=True, started_at=30)
    data = dict(
        check=dict(watch_history=True, history_gaps=[]),
        current=dict(facts={st.Preference.__tablename__: [dict(value=value)]}),
    )
    assert rolling_issue(data) == HISTORY_MISSING
    value["history_gaps"] = []
    assert rolling_issue(data) is None
    value.clear()
    assert rolling_issue(data) is None


@pytest.mark.parametrize("missing", ["rolling", "queued", "grant", "start", "future"])
def test_missing_signed_history_blocks_rolling_and_dispatch(setup_watch, missing):
    queued = missing != "rolling"
    from alerts.trading import bridge, management, trend_pending

    rt, spec = setup_watch("demo")
    set_history(rt, "full" if queued else "gap")
    spec["steps"][0]["condition"]["signal"]["points"][1]["price"] = "1.09795"
    with rt.factory.begin() as db:
        pid = start(db, spec)
    if queued:
        with rt.factory.begin() as db:
            management.tick(db, service.account(db, ACCOUNT))
            assert db.query(m.Command).filter_by(state="accepted").count() == 1
    else:
        rt.pump()
        assert len(rt.terminal.snapshot()["orders"]) == 3
        set_history(rt, "full")
    before = rt.terminal.snapshot()["orders"]
    with rt.factory.begin() as db:
        row = db.get(m.Plan, pid)
        grant = entry_preparation.prepared(db, row)
        assert grant.value["watch_v1"] and "history_gaps" in grant.value
        if missing == "grant":
            db.delete(grant)
            db.flush()
        elif missing in ("start", "future"):
            grant.value = dict(
                grant.value, started_at=None if missing == "start" else rt.tape.at + 1
            )
        else:
            grant.value = {k: v for k, v in grant.value.items() if k != "history_gaps"}
        if queued:
            assert bridge.dispatch(db, service.account(db, ACCOUNT), 1) is None
        else:
            _, approved = entry_preparation.latest(db, row)
            with pytest.raises(CapabilityError, match="缺少审批"):
                trend_pending.target(
                    db, service.account(db, ACCOUNT), row, approved, approved.steps[0], rt.tape.at
                )
    assert not rt.pump()
    assert rt.terminal.snapshot()["orders"] == before


@pytest.mark.parametrize("filled", [False, True])
def test_bad_entry_history_only_excluded_when_exit_only(setup_watch, filled):
    from alerts.simulation.freeze import freeze, stamp
    from alerts.simulation.jobs import Request

    rt, spec = setup_watch("demo")
    set_history(rt, "full")
    with rt.factory.begin() as db:
        pid = start(db, spec)
    rt.pump()
    if filled:
        _, blocked = advance(
            rt, dict(symbol="EURUSD", at=rt.tape.at + 60000, bars=[bar(rt.tape.at, "1.09800")])
        )
        assert not blocked
    with rt.factory.begin() as db:
        acct = service.account(db, ACCOUNT)
        grant = entry_preparation.prepared(db, db.get(m.Plan, pid))
        grant.value = {**grant.value, "history_gaps": "bad"}
        req = Request(
            account_id=ACCOUNT,
            plan_id=pid,
            version=1,
            snapshot=stamp(acct),
            origin="current",
            mode="quick",
            idempotency_key="current",
        )
        data = freeze(db, acct, req)
        if filled:
            assert not data["missing"]
            assert "审批历史" in data["check"]["entry_history_issue"]
            assert (
                "history_gaps"
                not in data["current"]["facts"][st.Preference.__tablename__][0]["value"]
            )
        else:
            assert any("审批历史" in m for m in data["missing"])
    if filled:
        from alerts.simulation.scenarios import exercise, scenario
        from fastapi.encoders import jsonable_encoder

        with scenario(jsonable_encoder(data)) as copy:
            result = exercise(copy, "Q05")
            assert result["outcome"] == "passed", result["reason"]
        assert all(o["status"] == "position" for o in rt.terminal.snapshot()["orders"])
