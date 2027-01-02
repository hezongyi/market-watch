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
    for key in ("oms_watch_accounts", "oms_touch_accounts", "oms_trend_pending_accounts"):
        monkeypatch.setattr(settings, key, frozenset({ACCOUNT}))
    tape = Tape(0)
    clock = st._simulation_clock.set(tape)
    engine = create_engine("sqlite://")
    st.bootstrap(engine)
    factory = sessionmaker(engine, expire_on_commit=False, info={"simulation_feed": tape})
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
    rt.tape.allow_gaps = mode == "practice"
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
