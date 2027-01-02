"""Regression cases from the EURUSD H4 close and expired protection incident."""

from types import SimpleNamespace as NS

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import Notification
from alerts.trading import (
    entry_signal,
    pending_capabilities,
    service,
    trend_pending,
    workflow_issues,
)
from alerts.trading.schemas import PlanSpec
from sqlalchemy import select
from test_trading_entry_modes import account_id as account_id
from test_trading_postgres import pg as pg
from test_trading_postgres import seed
from test_trading_trend_pending import rolling_spec


def test_resolution_timestamp_pg(pg):
    _, factory = pg
    seed(*pg)
    with factory.begin() as db:
        for payload in [{}, {"resolved_at": None}, {"resolved_at": 1798008005080}]:
            db.add(Notification(kind="trading", payload=payload))
        db.flush()
        assert len(list(db.scalars(select(Notification).where(workflow_issues.unresolved())))) == 2


def test_bounded_market_required(database, account_id, monkeypatch):
    with database.begin() as db:
        acct = service.account(db, account_id)
        monkeypatch.setattr(pending_capabilities, "admission", lambda _: True)
        step = PlanSpec.model_validate(
            rolling_spec(missed="chase", max_chase_r="0.2", window_minutes=5)
        ).steps[0]
        with pytest.raises(CapabilityError, match="追入"):
            pending_capabilities.require_admission(acct, step)
        pending_capabilities.require_admission(
            acct, PlanSpec.model_validate(rolling_spec()).steps[0]
        )


def test_legacy_close_waits_for_final_minute(monkeypatch):
    from alerts.trading import managed_exit

    source = PlanSpec.model_validate(rolling_spec()).steps[0].condition.signal
    end = 1798567200000
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *args: [(end - 60000, end)])
    from alerts import composite_series

    page = {"bars": []}
    monkeypatch.setattr(composite_series, "read_window", lambda *a, **kw: page)
    db = NS(info={})
    sample = dict(
        input_revision=2728,
        bar=dict(
            start=end - 14400000,
            end=end,
            complete=False,
            observed_minutes=239,
            close="1.06337",
            source_confirmed=True,
            time_closed=True,
        ),
    )
    with pytest.raises(CapabilityError, match="尾"):
        entry_signal.require_close_tail(db, source, sample)
    page["bars"] = [dict(start=end - 60000, end=end, complete=True)]
    entry_signal.require_close_tail(db, source, sample)
    sample["bar"].update(complete=True, observed_minutes=240, close="1.06339")
    entry_signal.require_close_tail(db, source, sample)

    def check():
        return entry_signal.freeze(
            sample["bar"],
            "1.06575",
            "below",
            "0.0021189836384287275",
            started=end - 86400000,
            cutoff=end + 500000,
            window_ms=300000,
            trend=True,
            previous="1.06713",
            prior_level="1.06582",
        )

    assert check()["execution_deadline"] == end + 300000
    sample["bar"]["close"] = "1.06576"
    assert check() is None


def test_gap_touch_only_inside_interval():
    rule = NS(direction="above", price="1.12")
    bars = [
        dict(start=0, end=60000, high="1.13", complete=True, source_confirmed=True),
        dict(start=60000, end=120000, high="1.11", complete=True, source_confirmed=True),
    ]
    assert not trend_pending.proven_touch(bars, rule, 1000, 120000)
    bars[1]["high"] = "1.12"
    assert trend_pending.proven_touch(bars, rule, 1000, 120000)
    assert not trend_pending.proven_touch(bars, rule, 1000, 119999)


def test_terminal_reservation_after_global_saturation(pg):
    from alerts import display_observations as obs
    from alerts import mt4_continuation as mt
    from alerts.market_datasets import register_dataset
    from alerts.storage import Base, ObservedMinute, now_ms
    from sqlalchemy import func, insert

    engine, factory = pg
    Base.metadata.create_all(engine)
    with factory.begin() as db:
        keys = []
        for name in ("old", "active"):
            identity = mt.identity_for(name, dict(environment="demo", broker="Dukascopy"), "EURUSD")
            register_dataset(
                db,
                identity,
                logical_symbol="EURUSD",
                label="EURUSD",
                calendar="utc0",
                precision=5,
                volume_kind="unavailable",
                volume_unit=None,
            )
            keys.append(identity.key)
        db.flush()
        db.execute(
            insert(ObservedMinute),
            [
                dict(
                    dataset_id=keys[0],
                    start=i * 60000,
                    epoch=1,
                    content={},
                    observed_at=i * 60000,
                    sequence=i,
                )
                for i in range(33024)
            ],
        )
        assert obs._has_capacity(db, keys[1], now_ms(), terminal=True)
        assert db.scalar(select(func.count()).select_from(ObservedMinute)) == 33024


def test_failure_detail(database, account_id):
    from alerts.trading import models as m
    from test_trading_commands import approved

    with database.begin() as db:
        acct = service.account(db, account_id)
        q = approved(db, acct)
        p = db.get(m.Plan, q.plan_id)
        service.event(
            db,
            acct,
            "management_blocked",
            dict(
                code="SOURCE_BINDING_CHANGED",
                message="已确认信号依据发生变化",
                context={"private": "hidden"},
            ),
            plan_id=p.id,
        )
        db.flush()
        event = next(
            e for e in service.plan_view(db, p)["timeline"] if e["kind"] == "management_blocked"
        )
        assert event["payload"] == dict(
            code="SOURCE_BINDING_CHANGED", message="已确认信号依据发生变化"
        )


@pytest.mark.parametrize("continuous", [False, True])
def test_eurusd_protection_through_seven_days(database, account_id, monkeypatch, continuous):
    from alerts import storage
    from alerts.trading import management
    from alerts.trading import models as m
    from test_trading_handoff import external_order, external_spec, prepare

    with database.begin() as db:
        acct = service.account(db, account_id)
        order = dict(external_order("90001"), lots="0.08", open_price="1.06953", sl="1.07500")
        acct.snapshot = {**acct.snapshot, "orders": [order]}
        acct.snapshot["quotes"]["EURUSD"].update(bid="1.06940", ask="1.06950")
        body = external_spec([order])
        end = storage.now_ms() + 168 * 3600000
        body.update(expires_at=end)
        if continuous:
            body.update(expires_at=None, management_end="until_flat")
        request = prepare(db, acct, body)
        service.apply_plan(db, acct, request)
        workflow_issues.scan(db, acct, end - 3600000)
        db.flush()

        def notices():
            return [
                e.payload["reason"]
                for e in db.scalars(select(m.Event).where(m.Event.kind == "workflow_issue"))
            ]

        assert ("expiring" in notices()) != continuous
    with database.begin() as db:
        at = end + 1000
        monkeypatch.setattr(storage, "datetime", NS(now=lambda tz: NS(timestamp=lambda: at / 1000)))
        acct = service.account(db, account_id)
        acct.observed_at = at
        acct.snapshot = {
            **acct.snapshot,
            "captured_at": at,
            "quotes": {
                "EURUSD": dict(bid="1.06267", ask="1.06275", observed_at=at, broker_time="native")
            },
        }
        management.tick(db, acct)
        management.tick(db, acct)
        workflow_issues.scan(db, acct, at)
        workflow_issues.scan(db, acct, at + 1)
        db.flush()
        commands = list(db.scalars(select(m.Command)))
        if continuous:
            assert len(commands) == 1 and commands[0].payload["action"] == "modify"
            assert float(commands[0].payload["sl"]) == 1.06953
        else:
            assert not commands and notices().count("expired") == 1
            assert db.get(m.Plan, request.plan_id).state == "expired"


def test_chase_cross_period_original_ceiling():
    from decimal import Decimal

    from alerts.trading.trend_chase import observe

    step = PlanSpec.model_validate(
        rolling_spec(missed="chase", max_chase_r="0.2", window_minutes=5)
    ).steps[0]
    prep = NS(value=dict(started_at=1))
    ticks = []

    def check(at, bid, start, price, sl):
        ask = str(Decimal(bid) + Decimal("0.00010"))
        ticks.append([at, bid, ask])
        tape = dict(
            epoch="a",
            since=1,
            ticks=ticks,
            tradable=[True] * len(ticks),
            sequence=len(ticks),
            bounded_market=True,
        )
        acct = NS(
            generation=3,
            snapshot=dict(
                trend_guard_v1=True,
                opening_agent_v2=True,
                captured_at=at,
                quotes={"EURUSD": dict(bid=bid, ask=ask)},
                opening_tapes={"EURUSD": tape},
            ),
        )
        payload = dict(
            step.intent.model_dump(),
            price=price,
            sl=sl,
            pending_until=500000,
            max_deviation="0.0002",
        )
        return observe(
            acct, prep, step, payload, Decimal("0.00001"), at, start, Decimal(bid) <= Decimal(price)
        )

    check(1000, "1.10010", 1, "1.10000", "1.10100")
    first = check(2000, "1.09990", 1, "1.10000", "1.10100")
    next_bar = check(3000, "1.09990", 2500, "1.09900", "1.10200")
    assert next_bar["guard"]["limit"] == first["guard"]["limit"] == "1.09980"
    assert next_bar["window"] == first["window"] == 302000
    with pytest.raises(CapabilityError, match="超限"):
        check(4000, "1.09979", 2500, "1.09900", "1.10200")


@pytest.mark.parametrize("outcome", ["send", "revised", "missing", "invalidated"])
def test_eurusd_h4_tail_to_dispatch(database, account_id, monkeypatch, outcome):
    from decimal import Decimal

    from alerts import composite_quotes, runtime_health, storage
    from alerts.trading import (
        bridge,
        candle_stop,
        inputs,
        managed_exit,
        management,
        references,
    )
    from alerts.trading import (
        models as m,
    )
    from test_trading_candle_initial import POLICY, SOURCE
    from test_trading_entry_modes import prepare_deferred, start_deferred

    now = storage.now_ms()
    from alerts import composite_series

    monkeypatch.setattr(composite_series, "read_window", lambda *a, **kw: dict(bars=[]))
    end = now - 2000
    left = end - 14400000
    body = rolling_spec()
    body.update(entry_deadline=now + 600000, expires_at=now + 900000)
    body["steps"] = body["steps"][:1]
    step = body["steps"][0]
    signal = step["condition"]["signal"]
    signal.pop("trend_pending_v1")
    signal.update(SOURCE.model_dump(), window_minutes=5, max_chase_atr="0.3")
    step["intent"].update(
        order_type="sell",
        price="1.06575",
        sizing="risk_budget_usd_v1",
        lots="0.1",
        max_loss_usd="15",
        entry_policy="candle_initial_v1",
    )
    step["intent"].pop("sl")
    step["intent"].pop("tp")
    step["initial_stop_v1"] = POLICY
    bar = dict(
        start=left,
        end=end,
        close="1.06337",
        low="1.06310",
        high="1.06841",
        observed_minutes=239,
        time_closed=True,
        source_confirmed=True,
        complete=False,
    )
    sample = dict(
        bar=bar,
        atr="0.0021189836384287275",
        history_revision="early",
        input_revision=2728,
        revision_id="R",
        history_version_id="H",
        algorithm="atr14",
    )
    prior = dict(start=left - 14400000, end=left, close="1.06713", complete=True)
    monkeypatch.setattr(entry_signal, "bind", lambda *a: None)
    monkeypatch.setattr(managed_exit, "verify_plan_trends", lambda *a: None)
    monkeypatch.setattr(references, "check_approval", lambda *a: None)
    monkeypatch.setattr(candle_stop, "binding", lambda *a, **kw: SOURCE)
    monkeypatch.setattr(entry_signal, "periods", lambda *a: iter([(left, end)]))
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *a: iter([(end - 60000, end)]))
    monkeypatch.setattr(entry_signal, "trend_cross", lambda *a: (prior, bar, "1.06582", "1.06575"))
    monkeypatch.setattr(inputs, "candle_capture_bar", lambda *a, **kw: sample)
    monkeypatch.setattr(inputs, "observation", lambda *a: (dict(confirmed_tail_ready=True), True))
    monkeypatch.setattr(
        composite_quotes, "sampled_observation", lambda _: dict(value="1.06338", observed_at=now)
    )
    monkeypatch.setattr(
        candle_stop,
        "resolve",
        lambda *a, **kw: dict(
            start=end,
            high="1.06338",
            low="1.06338",
            sl=candle_stop.level(
                dict(high="1.06338", low="1.06338"), "sell", "0.00001", "0.3", sample["atr"]
            ),
        ),
    )
    from sqlalchemy.orm import Session

    original = Session.get

    def get(self, cls, key, *args, **kwargs):
        if cls is storage.CompositeRevision and key == "R":
            return NS(id="R", mapping_id="M", history_version_id="H")
        return original(self, cls, key, *args, **kwargs)

    monkeypatch.setattr(Session, "get", get)
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = dict(
            acct.snapshot,
            quotes={
                "EURUSD": dict(bid="1.06338", ask="1.06348", observed_at=now, broker_time="native")
            },
        )
        role = db.get(storage.Preference, runtime_health.key("trading_management"))
        role.value = {**role.value, "watermark": {"workflow": 11}}
        saved = prepare_deferred(db, acct, body)
        start_deferred(db, acct, saved)
        plan = db.get(m.Plan, saved["id"])
        from alerts.trading.entry_preparation import prepared

        prep = prepared(db, plan)
        prep.value = dict(prep.value, started_at=left)
        management.tick(db, acct)
        db.flush()
        state = db.get(m.ConditionState, (plan.id, 1, "entry")).evidence
        assert not state.get("frozen_trigger") and state["cursor"] == left
        assert not db.scalar(select(m.Command))
    if outcome != "missing":
        bar.update(
            complete=True,
            observed_minutes=240,
            close="1.06580" if outcome == "invalidated" else "1.06339",
        )
        sample.update(input_revision=2729, history_revision="final")
    monkeypatch.setattr(
        management, "now_ms", lambda: end + (300000 if outcome == "missing" else 8000)
    )
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        db.flush()
        if outcome in ("invalidated", "missing"):
            assert not db.scalar(select(m.Command))
            assert db.get(m.ConditionState, (plan.id, 1, "entry")).evidence["cursor"] == end
            return
        (cmd,) = db.scalars(select(m.Command))
        assert Decimal(cmd.payload["sl"]) == Decimal("1.06402")
        assert cmd.expires_at <= end + 300000
    sample.update(input_revision=2730, history_revision="append")
    if outcome == "revised":
        bar["close"] = "1.06590"
    with database.begin() as db:
        acct = service.account(db, account_id)
        frame = bridge.dispatch(db, acct, 1)
        if outcome == "revised":
            assert frame is None
            management.tick(db, acct)
            assert db.get(m.Plan, plan.id).state == "paused_entries"
        else:
            assert frame and frame["payload"]["order_type"] == "sell"
        assert bridge.dispatch(db, acct, 1) is None
        assert len(list(db.scalars(select(m.Command)))) == 1


def test_ticket_risk_uses_verified_broker_price_and_fee_once():
    from decimal import Decimal

    order = dict(
        ticket="T",
        symbol="EURUSD",
        broker_time="1",
        status="pending",
        open_price="1.10200",
        sl="1.10400",
        lots="0.02",
        order_type="sell_limit",
    )
    live = dict(order, open_price="1.10300")
    snap = dict(
        complete=True,
        captured_at=100,
        orders=[live],
        opening_fee_rates={"T": "8"},
        instruments=[dict(symbol="EURUSD", tick_size="0.00001", tick_value="1")],
    )
    acct = NS(snapshot=snap, identity={"currency": "USD"}, sequence=1)
    result = service.pending_risk(acct, order, 100)
    assert result["price"] == live["open_price"]
    assert Decimal(result["risk"]) == Decimal("2.16")
    assert Decimal(result["fee"]) == Decimal("0.16")
    assert service.pending_risk(acct, order, 100000) is None
    live.update(broker_time="2")
    assert service.pending_risk(acct, order, 100) is None


def test_sparse_invalidation_waits_for_tail(monkeypatch):
    from alerts import composite_series
    from alerts.trading import managed_exit

    step = PlanSpec.model_validate(
        rolling_spec(
            invalidation=dict(price="1.10", direction="above", confirmation="close", timeframe="H4")
        )
    ).steps[0]
    end = 14400000
    bar = dict(
        start=0,
        end=end,
        source_confirmed=True,
        time_closed=True,
        complete=False,
        observed_minutes=239,
        close="1.11",
        input_revision=101,
    )
    monkeypatch.setattr(managed_exit, "candles_covering", lambda *a: [bar])
    monkeypatch.setattr(
        managed_exit,
        "scheduled_bars",
        lambda db, s, *a: [(end - 60000 if s.timeframe == "M1" else 0, end)],
    )

    def window(*args, **kw):
        assert kw["input_revision"] == 101
        return dict(bars=[])

    monkeypatch.setattr(composite_series, "read_window", window)
    with pytest.raises(CapabilityError, match="尾"):
        trend_pending.invalidated(NS(info={}), step, 0, {}, end)
    bar.update(complete=True, close="1.09")
    assert not trend_pending.invalidated(NS(info={}), step, 0, {}, end)


def test_sparse_tail_from_immutable_history(database, monkeypatch):
    from alerts.storage import CompositeRevision
    from test_composite_preparation import ready
    from test_trading_candle_initial import SOURCE

    revision_id = ready(database, monkeypatch)
    with database.begin() as db:
        revision = db.get(CompositeRevision, revision_id)
        source = SOURCE.model_copy(
            update=dict(
                composite_id=revision.composite_id,
                revision_id=revision_id,
                calendar=revision.rules["aggregation_calendar"],
            )
        )
        assert revision.seam > 180000

        def check(end):
            entry_signal.require_close_tail(
                db, source, dict(bar=dict(start=0, end=end, complete=False, input_revision=0))
            )

        check(120000)
        with pytest.raises(CapabilityError, match="尾"):
            check(180000)


def test_chase_manifest_requires_last_execution_quote(database, account_id, monkeypatch):
    with database.begin() as db:
        acct = service.account(db, account_id)
        monkeypatch.setattr(pending_capabilities, "admission", lambda _: True)
        snap = acct.snapshot
        q = snap["quotes"]["EURUSD"]
        at = snap["captured_at"]
        tape = dict(
            bounded_market=True,
            tradable=[True],
            ticks=[[at, q["bid"], q["ask"]]],
            since=at - 10,
            epoch="a",
            sequence=1,
        )
        acct.snapshot = dict(
            snap, trend_guard_v1=True, opening_agent_v2=True, opening_tapes={"EURUSD": tape}
        )
        step = PlanSpec.model_validate(
            rolling_spec(missed="chase", max_chase_r="0.2", window_minutes=5)
        ).steps[0]
        pending_capabilities.require_admission(acct, step)
        tape["ticks"][0][1] = "0.10"
        sym = pending_capabilities.report(acct, max(at, acct.observed_at))["symbols"]["EURUSD"]
        assert not sym["can_chase"] and sym["can_submit"]
        with pytest.raises(CapabilityError, match="追入"):
            pending_capabilities.require_admission(acct, step)


def test_unsent_gap_never_resubmits(monkeypatch):
    from alerts.trading import pending_entry

    plan = NS(id="p", approved_version=1, state="active")
    prior = NS(plan_id="p", version=1, account_id="a")

    def interrupted(*args):
        raise CapabilityError("TREND_COVERAGE_UNKNOWN", "等待补查")

    states = []
    monkeypatch.setattr(trend_pending, "target", interrupted)
    monkeypatch.setattr(pending_entry, "_state", lambda *a: states.append(a[-1]))
    for _ in range(2):
        assert (
            trend_pending.refresh_unsent(None, NS(id="a"), plan, None, None, prior, 100) == "wait"
        )
    assert plan.state == "active"
    assert all(s["reason"] == "TREND_COVERAGE_UNKNOWN" for s in states)
