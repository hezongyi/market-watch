from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest
from alerts.storage import now_ms
from alerts.trading import bridge, management, service
from alerts.trading import models as m
from alerts.trading.candle_capture import levels, protection_level, tighter_short_stop
from alerts.trading.schemas import (
    ApprovePlan,
    CandleCapture,
    Condition,
    ControlPlan,
    PlanSpec,
    SavePlan,
)
from sqlalchemy import select
from test_composite_chart import populated
from test_composite_quotes import quote_state
from test_trading_commands import snapshot


def test_short_levels_use_closed_reference_and_the_same_atr_buffer():
    reference = {"start": 100, "end": 200, "high": "1.08600", "low": "1.08000",
                 "source_confirmed": True}
    assert levels(reference, "0.00400") == {"entry": "1.078800", "initial_sl": "1.087200"}


def test_unconfirmed_reference_candle_cannot_create_trade_levels():
    with pytest.raises(ValueError, match="confirmed"):
        levels({"high": "1.2", "low": "1.1", "end": 200, "source_confirmed": False}, "0.01")


def test_one_time_protection_uses_breakout_high_and_only_tightens_short_risk():
    breakout = {"end": 300, "high": "1.08200", "low": "1.07800", "source_confirmed": True}
    proposed = protection_level(breakout, "0.00400")
    assert proposed == "1.083200"
    assert tighter_short_stop("1.087200", proposed)
    assert not tighter_short_stop("1.082000", proposed)
    assert not tighter_short_stop("0", "0")


def test_atr_and_candle_prices_must_be_finite_and_positive():
    with pytest.raises(ValueError):
        levels({"high": "1.2", "low": "1.1", "end": 2, "source_confirmed": True}, "0")


def test_capture_condition_is_distinct_from_the_existing_one_shot_crossing():
    condition = Condition.model_validate({
        "kind": "candle_capture",
        "source": "candle_capture_v1",
        "capture": {"composite_id": "series", "revision_id": "revision", "calendar": "ny17",
                    "timeframe": "H4", "max_chase_atr": "0.1"},
    })
    assert condition.capture.timeframe == "H4"
    assert condition.capture.multiplier == "0.3"
    assert condition.capture.period == 14


def test_m1_capture_is_demo_only_and_protects_on_second_closed_minute(capture_setup, monkeypatch):
    from alerts.trading.capture_management import _protect
    from alerts.trading.service import demo_only_capture

    db, acct, plan_view, _entry, _sample, observed = capture_setup
    plan = db.get(m.Plan, plan_view["id"])
    revision = db.get(m.Revision, (plan.id, plan.approved_version))
    spec_data = deepcopy(revision.spec)
    spec_data["steps"][0]["condition"]["capture"]["timeframe"] = "M1"
    spec = PlanSpec.model_validate(spec_data)
    step = spec.steps[0]
    assert step.condition.capture.timeframe == "M1"
    assert demo_only_capture(acct, spec) is False
    live_identity = SimpleNamespace(identity={**acct.identity, "environment": "live"})
    assert demo_only_capture(live_identity, spec) is True

    minute = observed // 60_000 * 60_000
    second = minute + 60_000
    at = second + 60_000
    ticket = "m1-protection-101"
    live = {"ticket": ticket, "symbol": "EURUSD", "order_type": "sell", "lots": "0.04",
            "open_price": "1.08790", "sl": "1.101300", "tp": "0", "status": "position",
            "broker_time": "native"}
    acct.snapshot = {**acct.snapshot, "orders": [live],
                     "quotes": {**acct.snapshot["quotes"], "EURUSD": {
                         **acct.snapshot["quotes"]["EURUSD"], "bid": "1.09000", "ask": "1.09010"}}}
    state = {"status": "managing", "ticket": ticket, "filled": True, "fill_checked": True,
             "entry": "1.08790", "initial_sl": "1.101300", "trigger_bar_start": second}

    from alerts.trading import inputs
    monkeypatch.setattr(inputs, "candle_capture_bar", lambda *args, **kwargs: {
        "bar": {"start": second, "end": at, "high": "1.092000", "low": "1.087000",
                "source_confirmed": True},
        "atr": "0.001000", "history_revision": "m1-test",
    })

    with db.begin_nested():
        assert _protect(db, acct, plan, spec, step, state, live, at)
        command = db.query(m.Command).filter(m.Command.plan_id == plan.id,
            m.Command.payload["action"].as_string() == "modify").one()
        assert command.payload["ticket"] == ticket
        assert Decimal(command.payload["sl"]) == Decimal("1.092300")
        assert state["protection_status"] == "sent"
        assert state["protection_command_id"] == command.id


def test_m1_atr_uses_confirmed_window_without_creating_full_history_run(monkeypatch):
    from alerts.trading.inputs import confirmed_atr

    bars = [{"start": i * 60_000, "end": (i + 1) * 60_000,
             "source_confirmed": True, "complete": True,
             "open": "1.40000", "high": "1.40100", "low": "1.39900", "close": "1.40050"}
            for i in range(16)]
    page = {"timeframe": "M1", "bars": bars, "revision_id": "r1", "input_revision": 3,
            "history_version_id": "h1", "history_revision": "rev1"}
    seen = {}

    def calculate(rows, spec):
        seen["rows"] = len(rows)
        return {"series": [{"key": "value", "values": [
            {"time": row["start"], "value": 0.001 if i >= 14 else None}
            for i, row in enumerate(rows)]}]}

    monkeypatch.setattr("alerts.chart_indicators.calculate", calculate)
    result = confirmed_atr(None, page, bars[-1], bars[-1]["end"])
    assert seen["rows"] == 16
    assert result["atr"] == "0.001"
    assert result["algorithm"] == "atr14-m1-window-v1"
    assert result["run_id"] == "m1-window:r1:960000"


def test_capture_condition_requires_a_bounded_market_chase():
    with pytest.raises(ValueError):
        Condition.model_validate({
            "kind": "candle_capture",
            "source": "candle_capture_v1",
            "capture": {"composite_id": "series", "revision_id": "revision", "calendar": "ny17",
                        "timeframe": "D1"},
        })


def test_capture_plan_uses_risk_sizing_without_fake_fixed_prices():
    plan = PlanSpec.model_validate({
        "title": "H4 short capture",
        "expires_at": 1_900_000_000_000,
        "entry_deadline": 1_900_000_000_000,
        "max_account_risk_usd": "50",
        "steps": [{
            "id": "entry",
            "condition": {"kind": "candle_capture", "source": "candle_capture_v1",
                          "capture": {"composite_id": "series", "revision_id": "revision",
                                      "calendar": "ny17", "timeframe": "H4", "max_chase_atr": "0.1"}},
            "intent": {"action": "open", "symbol": "EURUSD", "rule_version": "broker-v1",
                       "order_type": "sell_stop", "lots": "0.1", "price": None, "sl": None,
                       "sizing": "risk_budget_usd_v1", "entry_policy": "candle_capture_v1",
                       "max_spread": "0.0003", "max_deviation": "0.001", "max_loss_usd": "50"},
        }],
    })
    assert plan.steps[0].intent.entry_policy == "candle_capture_v1"


def test_capture_plan_cannot_use_fixed_sizing_or_a_market_order_template():
    base = {
        "title": "invalid capture", "expires_at": 1_900_000_000_000, "max_account_risk_usd": "50",
        "steps": [{"id": "entry", "condition": {"kind": "candle_capture", "source": "candle_capture_v1",
                     "capture": {"composite_id": "series", "revision_id": "revision", "calendar": "ny17",
                                 "timeframe": "H4", "max_chase_atr": "0.1"}},
            "intent": {"action": "open", "symbol": "EURUSD", "rule_version": "broker-v1",
                       "order_type": "sell", "lots": "0.1", "sizing": "fixed_lots_v1",
                       "entry_policy": "candle_capture_v1", "max_spread": "0.0003",
                       "max_deviation": "0.001", "max_loss_usd": "50"}}],
    }
    with pytest.raises(ValueError):
        PlanSpec.model_validate(base)


@pytest.mark.parametrize("timeframe", ["H4", "D1"])
def test_capture_sample_waits_for_confirmed_atr14_warmup(database, monkeypatch, timeframe):
    from alerts.capabilities.context import CapabilityError
    from alerts.composite_series import period
    from alerts.trading.inputs import candle_capture_sample

    composite_id, revision_id, _ = populated(database, monkeypatch)
    at = 200010000
    quote_state(database, revision_id, at, ready=True)
    monkeypatch.setattr("alerts.composite_quotes.session_status",
                        lambda *args: {"market_session": "scheduled_open", "calendar_verified": True})
    monkeypatch.setattr("alerts.live_confirmation.health", lambda *args: {})
    from alerts import composite_chart

    requested_counts = []
    chart_page = composite_chart.chart_page

    def capture_page(*args, **kwargs):
        requested_counts.append(kwargs["count"])
        return chart_page(*args, **kwargs)

    monkeypatch.setattr(composite_chart, "chart_page", capture_page)
    with database.begin() as db:
        from alerts.storage import CompositeRevision

        revision = db.get(CompositeRevision, revision_id)
        binding = CandleCapture(composite_id=composite_id, revision_id=revision_id,
            calendar=revision.rules["aggregation_calendar"], timeframe=timeframe, max_chase_atr="0.1")
        with pytest.raises(CapabilityError, match="warming up") as error:
            candle_capture_sample(db, binding, at=at)
        assert error.value.code == "ANALYSIS_INPUT_PENDING"
        assert requested_counts == [16]
        current_start, current_end = period(at, timeframe, binding.calendar)
        assert current_end > current_start


def test_capture_sample_uses_latest_confirmed_candle_and_shared_atr14(database, monkeypatch):
    from alerts.composite_series import period
    from alerts.trading.inputs import candle_capture_sample

    composite_id, revision_id, _ = populated(database, monkeypatch)
    at = 200010000
    quote_state(database, revision_id, at, ready=True)
    monkeypatch.setattr("alerts.composite_quotes.session_status",
                        lambda *args: {"market_session": "scheduled_open", "calendar_verified": True})
    monkeypatch.setattr("alerts.live_confirmation.health", lambda *args: {})
    from alerts import composite_chart, fixed_indicators

    page_reader = composite_chart.chart_page
    requested_counts = []

    def capture_page(*args, **kwargs):
        requested_counts.append(kwargs["count"])
        page = page_reader(*args, **kwargs)
        timeframe = args[2] if len(args) > 2 else "H4"
        calendar = "ny17"
        current_start, _ = period(at, timeframe, calendar)
        duration = 14_400_000
        page["bars"] = [{"start": current_start - duration, "end": current_start,
                         "high": "1.08600", "low": "1.08000", "source_confirmed": True}]
        return page

    monkeypatch.setattr(composite_chart, "chart_page", capture_page)
    atr_run = SimpleNamespace(status="complete", id="shared-atr14", algorithm="talib", input_revision=1)
    monkeypatch.setattr(fixed_indicators, "request", lambda *args, **kwargs: atr_run)
    monkeypatch.setattr(fixed_indicators, "outputs", lambda db, run, start, end: [{
        "start": start, "initialized": True, "values": {"value": "0.00400"}}])
    with database.begin() as db:
        from alerts.storage import CompositeRevision

        revision = db.get(CompositeRevision, revision_id)
        binding = CandleCapture(composite_id=composite_id, revision_id=revision_id,
            calendar=revision.rules["aggregation_calendar"], timeframe="H4", max_chase_atr="0.1")
        sample = candle_capture_sample(db, binding, at=at)
    assert requested_counts == [16]
    assert sample["reference_end"] <= sample["current_bar_start"]
    assert sample["entry"] == "1.078800"
    assert sample["initial_sl"] == "1.087200"
    assert sample["atr14"] == "0.00400"


@pytest.mark.parametrize("changed_before_close, succeeds", [(None, True), (123, False)])
def test_confirmed_atr_reuses_completed_run_only_when_new_inputs_follow_close(
        monkeypatch, changed_before_close, succeeds):
    from alerts import fixed_indicators
    from alerts.capabilities.context import CapabilityError
    from alerts.trading.inputs import confirmed_atr

    close = 14_400_000
    pending = SimpleNamespace(status="pending", group_key="observed-atr", id="pending",
                              algorithm="observed-v1:talib")
    completed = SimpleNamespace(status="complete", group_key="observed-atr", id="complete",
                                algorithm="observed-v1:talib", target_end=close,
                                cursor=close, input_revision=8)

    class ReadOnlyDB:
        def scalars(self, _query):
            return iter([completed])

        def scalar(self, _query):
            return changed_before_close

    monkeypatch.setattr(fixed_indicators, "request", lambda *args, **kwargs: pending)
    monkeypatch.setattr(fixed_indicators, "outputs", lambda db, run, start, end: [{
        "start": start, "initialized": True, "values": {"value": "0.00400"},
    }] if run is completed else [])
    page = {"revision_id": "revision", "input_revision": 10, "history_version_id": "history",
            "history_revision": "history-revision"}
    bar = {"start": close - 14_400_000, "end": close, "source_confirmed": True}

    if succeeds:
        result = confirmed_atr(ReadOnlyDB(), page, bar, close)
        assert result["run_id"] == "complete"
        assert result["input_revision"] == 10
    else:
        with pytest.raises(CapabilityError, match="warming up"):
            confirmed_atr(ReadOnlyDB(), page, bar, close)


@pytest.fixture
def capture_setup(database, monkeypatch):
    from alerts.trading import inputs
    from alerts.trading import models as models

    composite_id, revision_id, _ = populated(database, monkeypatch)
    snap = snapshot()
    observed = snap.captured_at
    sample = {"source": "candle_capture_v1", "observed_at": observed, "quote": "1.10000",
              "epoch": 1, "mode": "stream_quote", "timeframe": "H4", "calendar": "ny17",
              "reference_start": observed - 14_400_000, "reference_end": observed,
              "reference_bar": {"start": observed - 14_400_000, "end": observed,
                                "high": "1.10100", "low": "1.09000", "source_confirmed": True},
              "atr14": "0.00100", "entry": "1.089700", "initial_sl": "1.101300",
              "current_bar_start": observed, "current_bar_end": observed + 14_400_000,
              "revision_id": revision_id, "input_revision": 1, "history_version_id": "history-v1",
              "history_revision": "source-v1", "indicator_run_id": "atr-v1", "indicator_algorithm": "talib"}
    current_sample = [dict(sample)]
    monkeypatch.setattr(inputs, "candle_capture_sample", lambda *args, **kwargs: deepcopy(current_sample[0]))
    with database.begin() as db:
        acct = models.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("capture"),
                              enabled=True, snapshot=snap.model_dump(), observed_at=observed,
                              generation=1, sequence=1)
        db.add(acct)
        db.flush()
        plan = service.save_plan(db, acct, SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="save-capture", spec={
                "title": "H4 capture", "expires_at": observed + 86_400_000,
                "entry_deadline": observed + 86_400_000, "max_account_risk_usd": "100",
                "steps": [{"id": "entry", "condition": {"kind": "candle_capture",
                    "source": "candle_capture_v1", "capture": {"composite_id": composite_id,
                        "revision_id": revision_id, "calendar": "ny17", "timeframe": "H4",
                        "max_chase_atr": "0.1"}}, "intent": {"action": "open", "symbol": "EURUSD",
                        "rule_version": "v1", "order_type": "sell_stop", "lots": "0.10",
                        "price": None, "sl": None, "sizing": "risk_budget_usd_v1",
                        "entry_policy": "candle_capture_v1", "max_spread": "0.00030",
                        "max_deviation": "0.00020", "max_loss_usd": "50"}}],
            }))
        service.approve_plan(db, acct, ApprovePlan(account_id=acct.id, plan_id=plan["id"], version=1,
            digest=plan["digest"], idempotency_key="approve-capture"))
        service.control_plan(db, acct, ControlPlan(account_id=acct.id, plan_id=plan["id"], version=1,
            control="activate", idempotency_key="activate-capture"))
        management.tick(db, acct)
        command = db.query(m.Command).filter_by(plan_id=plan["id"]).one()
        assert command.state == "accepted"
        assert command.payload["order_type"] == "sell_stop"
        assert command.payload["price"] == "1.089700"
        assert command.payload["sl"] == "1.101300"
        assert command.payload["lots"] == "0.04"

        yield db, acct, plan, command, current_sample, observed


def test_new_reference_before_dispatch_rejects_stale_entry(capture_setup):
    db, acct, plan, command, current_sample, observed = capture_setup
    current_sample[0]["reference_start"] = observed
    assert bridge.dispatch(db, acct, acct.generation) is None
    assert command.state == "rejected"


def test_expired_capture_records_one_event_and_notification_across_worker_ticks(capture_setup, monkeypatch):
    from alerts.storage import Notification

    db, acct, plan, command, _current_sample, observed = capture_setup
    cutoff = observed - 1
    revision = db.get(m.Revision, (plan["id"], 1))
    revision.spec = {**revision.spec, "entry_deadline": cutoff, "expires_at": cutoff}
    row = db.get(m.Plan, plan["id"])
    row.state = "expired"
    command.state = "rejected"
    monkeypatch.setattr(management, "now_ms", lambda: cutoff + 1)

    management.tick(db, acct)
    management.tick(db, acct)

    events = db.scalars(select(m.Event).where(
        m.Event.account_id == acct.id,
        m.Event.plan_id == row.id,
        m.Event.kind == "plan_expired",
    )).all()
    assert len(events) == 1
    assert events[0].source_key == f"capture-entry-expired:{row.id}:1:entry"
    notices = db.scalars(select(Notification).where(
        Notification.payload["context"]["trading_event_id"].as_string() == events[0].id,
    )).all()
    assert len(notices) == 1


def test_approved_capture_enqueues_one_broker_stop_with_computed_risk_size(capture_setup, monkeypatch):
    from alerts.storage import now_ms
    from alerts.trading import inputs

    db, acct, plan, command, current_sample, observed = capture_setup
    with db.begin_nested():
        # A new closed reference bar safely replaces the still-pending order.
        command.state = "succeeded"
        pending = {"ticket": "100", "symbol": "EURUSD", "order_type": "sell_stop", "lots": "0.04",
                   "open_price": "1.089700", "sl": "1.101300", "tp": "0", "status": "pending",
                   "broker_time": "native"}
        command.result = {"order": pending}
        acct.snapshot = {**acct.snapshot, "orders": [pending]}
        current_sample[0].update(reference_start=observed, reference_end=observed + 14_400_000,
            reference_bar={"start": observed, "end": observed + 14_400_000,
                           "high": "1.10000", "low": "1.08830", "source_confirmed": True},
            entry="1.088000", initial_sl="1.100300", current_bar_start=observed + 14_400_000,
            current_bar_end=observed + 28_800_000)
        management.tick(db, acct)
        modify = next((item for item in db.query(m.Command).all() if item.payload["action"] == "modify"), None)
        assert modify is not None, {"plan_state": db.get(m.Plan, plan["id"]).state,
                                   "conditions": service.plan_view(db, db.get(m.Plan, plan["id"]))["conditions"],
                                   "commands": [(c.step_id, c.state, c.payload) for c in db.query(m.Command).all()]}
        assert modify.payload["price"] == "1.088000"
        assert modify.payload["sl"] == "1.100300"

        # Once Bid reaches the buffered entry, the signal freezes and the old
        # pending order must be positively canceled before the market catch-up.
        modify.state = "succeeded"
        moved = {**pending, "open_price": "1.088000", "sl": "1.100300"}
        modify.result = {"order": moved}
        acct.snapshot = {**acct.snapshot, "orders": [moved]}
        acct.snapshot["quotes"]["EURUSD"].update(bid="1.08790", ask="1.08800", observed_at=now_ms())
        current_sample[0]["quote"] = "1.08790"
        management.tick(db, acct)
        cancel = db.query(m.Command).filter(m.Command.payload["action"].as_string() == "cancel").one()
        assert cancel.payload["ticket"] == "100"
        cancel.state = "succeeded"
        cancel.result = {"order": {**moved, "status": "cancelled"}}
        acct.snapshot = {**acct.snapshot, "orders": [], "history": [{**moved, "status": "cancelled"}]}
        management.tick(db, acct)
        catchup = db.query(m.Command).filter(
            m.Command.payload["action"].as_string() == "open",
            m.Command.step_id != "entry").one()
        assert catchup.payload["order_type"] == "sell"
        assert catchup.payload["price"] == "1.08790"
        assert catchup.payload["sl"] == "1.100300"

        # The breakout candle is consumed once, after it closes. Its high plus
        # 0.3 ATR tightens the stop; repeated worker ticks cannot create a new target.
        catchup.state = "succeeded"
        position = {"ticket": "101", "symbol": "EURUSD", "order_type": "sell",
                    "lots": catchup.payload["lots"], "open_price": "1.08790", "sl": "1.100300",
                    "tp": "0", "status": "position", "broker_time": "native"}
        catchup.result = {"order": position}
        acct.snapshot = {**acct.snapshot, "orders": [position]}
        # Reconcile the successful entry receipt to the live position before
        # expiring the entry window, as the background worker normally does.
        management.tick(db, acct)
        expired_at = now_ms() - 1
        plan_row = db.get(m.Plan, plan["id"])
        plan_row.state = "expired"
        approved_revision = db.get(m.Revision, (plan["id"], 1))
        approved_revision.spec = {**approved_revision.spec, "expires_at": expired_at,
                                  "entry_deadline": expired_at}
        monkeypatch.setattr("alerts.composite_series.period",
            lambda at, timeframe, calendar: (current_sample[0]["current_bar_start"] + 14_400_000,
                                              current_sample[0]["current_bar_start"] + 28_800_000))
        monkeypatch.setattr(inputs, "candle_capture_bar", lambda *args, **kwargs: {
            "bar": {"start": current_sample[0]["current_bar_start"],
                    "end": current_sample[0]["current_bar_end"], "high": "1.092000",
                    "low": "1.087000", "source_confirmed": True},
            "atr": "0.001000", "history_revision": "breakout-v1"})
        management.tick(db, acct)
        management.tick(db, acct)
        protect = next((item for item in db.query(m.Command).all() if item.payload["action"] == "modify"
                        and item.payload.get("ticket") == "101"), None)
        state = service.plan_view(db, db.get(m.Plan, plan["id"]))["conditions"][0]["evidence"]
        assert db.get(m.Plan, plan["id"]).state == "expired"
        assert protect is not None, {"state": {key: state.get(key) for key in ("status", "triggered", "trigger_bar_start",
                                     "current_bar_start", "protection_status", "protection_error", "reason")},
                                     "blockers": service.state(db, acct)["blockers"],
                                     "plan": db.get(m.Plan, plan["id"]).state,
                                     "commands": [(c.state, c.payload["action"], c.payload.get("ticket"))
                                                  for c in db.query(m.Command).all()]}
        assert protect.payload["ticket"] == "101"
        assert Decimal(protect.payload["sl"]) == Decimal("1.092300")
        protect.state = "succeeded"
        protected = {**position, "sl": "1.092300"}
        protect.result = {"order": protected}
        acct.snapshot = {**acct.snapshot, "orders": [protected]}
        management.tick(db, acct)
        assert db.query(m.Command).count() == 5
        acct.snapshot = {**acct.snapshot, "orders": [{**protected, "sl": "1.091000"}]}
        management.tick(db, acct)
        view = service.plan_view(db, db.get(m.Plan, plan["id"]))
        final_state = view["conditions"][0]["evidence"]
        assert final_state["reason"] == "protection_receipt_snapshot_mismatch"
        evidence = [e for e in view["timeline"] if e["kind"] == "capture_protected"]
        assert len(evidence) == 1
        assert evidence[0]["command_id"] == protect.id
        proof = evidence[0]["payload"]
        assert proof["sl"] == protected["sl"]
        assert proof["version"] == protect.version
        assert proof["step_id"] == approved_revision.spec["steps"][0]["id"]
        assert proof["protection_evidence"] == {
            "protection_sl": protect.payload["sl"], "breakout_atr": "0.001000",
            "protection_revision": "breakout-v1",
            "breakout_bar": {"start": current_sample[0]["current_bar_start"],
                             "end": current_sample[0]["current_bar_end"],
                             "high": "1.092000", "low": "1.087000", "source_confirmed": True},
        }
        assert db.query(m.Command).count() == 5


@pytest.fixture
def pending_capture(capture_setup):
    db, acct, plan, cmd, samples, at = capture_setup
    order = {"ticket": "51", "symbol": "EURUSD", "order_type": "sell_stop", "lots": "0.04",
             "open_price": cmd.payload["price"], "sl": cmd.payload["sl"], "tp": "0",
             "status": "pending", "broker_time": "native", "open_time": "native",
             "comment": "MW:" + cmd.id[:20]}
    cmd.state, cmd.result = "succeeded", {"order": order}
    acct.snapshot = {**acct.snapshot, "orders": [order]}
    management.tick(db, acct)
    return db, acct, db.get(m.Plan, plan["id"]), order, samples[0], at


@pytest.mark.parametrize("mode", ["expire", "pause", "resize"])
def test_reused_pending_ticket_is_never_cancelled(pending_capture, mode):
    db, acct, plan, order, sample, at = pending_capture
    acct.snapshot={**acct.snapshot,"orders":[dict(order,open_time="new-opening")]}
    if mode=="expire":
        rev=db.get(m.Revision,(plan.id,1))
        rev.spec={**rev.spec,"entry_deadline":at-1,"expires_at":at-1}
    elif mode=="pause":
        plan.state="paused_entries"
    else:
        sample.update(reference_start=at,entry="1.0799987",initial_sl="1.1013018")
    management.tick(db,acct)
    assert db.query(m.Command).count()==1
    assert db.get(m.ConditionState,(plan.id,1,"entry")).evidence["reason"]=="TICKET_CONFLICT"


def test_reused_pending_ticket_cannot_claim_a_new_position(pending_capture):
    db, acct, plan, order, _, _ = pending_capture
    acct.snapshot = {**acct.snapshot, "orders": [dict(order, status="position", order_type="sell",
        open_time="different-opening", comment="unrelated")]}
    management.tick(db, acct)
    state = db.get(m.ConditionState, (plan.id, 1, "entry")).evidence
    assert not state.get("filled")
    assert state["reason"] == "TICKET_CONFLICT"
    assert db.query(m.Command).count() == 1


@pytest.mark.parametrize("mode", ["expire", "pause", "resize"])
def test_cancel_before_replace_or_finish(pending_capture, mode):
    db, acct, plan, order, sample, at = pending_capture
    if mode == "expire":
        rev = db.get(m.Revision, (plan.id, 1))
        rev.spec = {**rev.spec, "entry_deadline": at - 1, "expires_at": at - 1}
    elif mode == "pause":
        plan.state = "paused_entries"
    else:
        sample.update(reference_start=at, entry="1.0799987", initial_sl="1.1013018")
    management.tick(db, acct)
    management.tick(db, acct)
    cancel = db.query(m.Command).filter_by(state="accepted").one()
    assert cancel.payload["action"] == "cancel"
    assert plan.state != "expired"
    cancel.state, cancel.result = "succeeded", {"order": {**order, "status": "cancelled"}}
    acct.snapshot = {**acct.snapshot, "orders": [], "history": [cancel.result["order"]]}
    management.tick(db, acct)
    if mode == "expire":
        assert plan.state == "expired"
        assert db.query(m.Command).count() == 2
        return
    if mode == "pause":
        assert db.query(m.Command).count() == 2
        plan.state = "active"
        management.tick(db, acct)
    replacement = db.query(m.Command).filter_by(state="accepted").one().payload
    assert replacement["action"] == "open"
    if mode == "resize":
        assert replacement["lots"] == "0.02"
        assert Decimal(replacement["price"]) == Decimal("1.07999")
        assert Decimal(replacement["sl"]) == Decimal("1.10131")


def test_offline_fill_then_stop_is_terminal(pending_capture):
    db, acct, plan, order, sample, at = pending_capture
    acct.snapshot = {**acct.snapshot, "orders": [], "history": [{**order, "status": "closed", "order_type": "sell"}]}
    for _ in range(3):
        management.tick(db, acct)
    assert plan.state == "completed"
    assert db.query(m.Command).count() == 1


def test_cancel_race_never_chases_after_fill(pending_capture):
    db, acct, plan, order, sample, at = pending_capture
    acct.snapshot["quotes"]["EURUSD"].update(bid="1.08969", ask="1.08979")
    sample["quote"] = "1.08969"
    management.tick(db, acct)
    cancel = db.query(m.Command).filter_by(state="accepted").one()
    cancel.state = "rejected"
    acct.snapshot = {**acct.snapshot, "orders": [{**order, "status": "position", "order_type": "sell"}]}
    management.tick(db, acct)
    assert db.query(m.ConditionState).one().evidence["filled"]
    assert db.query(m.Command).count() == 2


def test_full_day_with_restart_and_offline_deadline(pending_capture, monkeypatch):
    db, acct, plan, order, sample, at = pending_capture
    for index in range(1, 7):
        clock = at + index * 14_400_000
        for module in ("management", "capture_management", "bridge"):
            monkeypatch.setattr("alerts.trading." + module + ".now_ms", lambda: clock)
        sample.update(reference_start=clock-14_400_000, current_bar_start=clock,
                      entry=str(Decimal("1.08970") + index * Decimal("0.00001")), observed_at=clock)
        acct.observed_at = clock
        quote = {**acct.snapshot["quotes"]["EURUSD"], "observed_at": clock}
        acct.snapshot = {**acct.snapshot, "captured_at": clock, "quotes": {"EURUSD": quote},
                         "broker_online": index != 6}
        db.flush()
        db.expire_all()
        management.tick(db, acct)
        if index == 6:
            assert plan.state == "active"
            assert not db.query(m.Command).filter_by(state="accepted").count()
            acct.snapshot = {**acct.snapshot, "broker_online": True}
            management.tick(db, acct)
        pending = db.query(m.Command).filter_by(state="accepted").one()
        pending.state = "succeeded"
        if index < 6:
            assert pending.payload["action"] == "modify"
            order = {**order, "open_price": pending.payload["price"]}
            pending.result = {"order": order}
            acct.snapshot = {**acct.snapshot, "orders": [order]}
        else:
            assert pending.payload["action"] == "cancel"
            pending.result = {"order": {**order, "status": "cancelled"}}
            acct.snapshot = {**acct.snapshot, "orders": [], "history": [pending.result["order"]]}
        management.tick(db, acct)
        management.tick(db, acct)
    assert plan.state == "expired"
    assert db.query(m.Command).count() == 7


def test_fill_bar_tracks_open_time_not_reconnection():
    from alerts.composite_series import period
    from alerts.trading.order_target import fill_bar

    binding = SimpleNamespace(timeframe="H4", calendar="ny17")
    snapshot = {"captured_at": 1_800_000_000_000, "broker_clock": 1_800_007_200}
    state = {"submitted_at": 1_799_910_000_000, "broker_offset": 7200}
    order = {"open_time": "2027.01.15 00:00:00"}
    from datetime import datetime, timezone
    actual = int(datetime(2027, 1, 14, 22, tzinfo=timezone.utc).timestamp() * 1000)
    assert fill_bar(snapshot, order, binding, state) == period(actual, "H4", "ny17")[0]
    state["broker_offset"] = 3600
    assert fill_bar(snapshot, order, binding, state) is None


def test_native_expiry_survives_replacement(pending_capture):
    db, acct, plan, order, sample, at = pending_capture
    acct.snapshot = {**acct.snapshot, "pending_expiry_v1": True, "pending_expiry_receipt_v1": True}
    sample.update(reference_start=at, entry="1.0799987", initial_sl="1.1013018")
    management.tick(db, acct)
    cancel = db.query(m.Command).filter_by(state="accepted").one()
    cancel.state, cancel.result = "succeeded", {"order": {**order, "status": "cancelled"}}
    acct.snapshot = {**acct.snapshot, "orders": [], "history": [cancel.result["order"]]}
    management.tick(db, acct)
    new = db.query(m.Command).filter_by(state="accepted").one()
    assert new.payload["pending_until"] == at + 86_400_000
    assert new.expires_at < new.payload["pending_until"]


def test_market_catchup_over_limit_is_frozen(pending_capture):
    db, acct, plan, order, sample, at = pending_capture
    acct.snapshot["quotes"]["EURUSD"].update(bid="1.08800", ask="1.08810")
    sample["quote"] = "1.08800"
    management.tick(db, acct)
    cancel = db.query(m.Command).filter_by(state="accepted").one()
    cancel.state, cancel.result = "succeeded", {"order": {**order, "status": "cancelled"}}
    acct.snapshot = {**acct.snapshot, "orders": []}
    management.tick(db, acct)
    assert db.query(m.ConditionState).one().evidence["reason"] == "market_chase_limit"
    assert db.query(m.Command).count() == 2


@pytest.mark.parametrize("recovery", ["within_limit", "outside_limit", "missing_evidence", "requote", "revised", "late_revision"])
def test_deferred_capture_freezes_first_source_signal_during_terminal_outage(capture_setup, monkeypatch, recovery):
    from alerts.trading import capture_management, entry_preparation
    from alerts.trading.candle_capture import capture_period
    from test_trading_entry_modes import prepare_deferred, start_deferred

    db, acct, prior, old_command, samples, _ = capture_setup
    old_command.state = "expired"
    db.get(m.Plan, prior["id"]).state = "archived"
    db.flush()
    at = now_ms() - 3000
    clock = [at]
    for module in (management, capture_management, entry_preparation):
        monkeypatch.setattr(module, "now_ms", lambda: clock[0])
    start, end = capture_period(at, "H4", "ny17")
    samples[0].update(observed_at=at, reference_start=start-14_400_000, reference_end=start,
                      current_bar_start=start, current_bar_end=end)
    snapshot = acct.snapshot
    acct.snapshot = {**snapshot, "ea_online": False}
    approved = prepare_deferred(db, acct, prior["spec"])
    management.tick(db, acct)
    assert db.get(m.ConditionState, (approved["id"], 1, "entry")) is None
    start_deferred(db, acct, approved)
    management.tick(db, acct)
    state = db.get(m.ConditionState, (approved["id"], 1, "entry"))
    assert state.evidence["activation_reference"]["reference_end"] == start

    clock[0] = at + (16_000 if recovery == "missing_evidence" else 1000)
    samples[0].update(observed_at=clock[0], quote="1.08969")
    management.tick(db, acct)
    if recovery == "missing_evidence":
        assert state.evidence["reason"] == "CAPTURE_EVIDENCE_GAP"
        assert not state.evidence.get("frozen_trigger")
        return
    assert state.evidence["frozen_trigger"]["entry"] == "1.089700"
    assert state.evidence["frozen_trigger"]["observed_at"] == at + 1000
    frozen = state.evidence["frozen_trigger"]["source"]
    bar = dict(frozen["reference_bar"])
    monkeypatch.setattr("alerts.trading.inputs.candle_capture_bar", lambda *a, **kw: {
        "bar": bar, "history_revision": frozen["history_revision"], "atr": frozen["atr14"]})
    if recovery == "revised":
        bar["low"] = "1.08000"
    clock[0] = at + 2000
    bid = "1.08800" if recovery == "outside_limit" else "1.08965"
    samples[0].update(observed_at=clock[0], quote=bid, reference_start=start, reference_end=end,
                      entry="1.085", initial_sl="1.090", atr14="0.003")
    acct.snapshot = {**snapshot, "captured_at": at, "quotes": {**snapshot["quotes"], "EURUSD": {
        **snapshot["quotes"]["EURUSD"], "bid": bid, "ask": str(Decimal(bid) + Decimal("0.00010")),
        "observed_at": clock[0]}}}
    acct.observed_at = at
    management.tick(db, acct)
    new_command = db.scalar(select(m.Command).where(m.Command.plan_id == approved["id"]))
    if recovery == "revised":
        assert new_command is None
        assert state.evidence["reason"] == "SOURCE_BINDING_CHANGED"
        return
    if recovery == "late_revision":
        bar["low"] = "1.08000"
        assert bridge.dispatch(db, acct, 1) is None
        assert new_command.generation is None and new_command.result["code"] == "SOURCE_BINDING_CHANGED"
        return
    if recovery == "outside_limit":
        assert new_command is None
        assert state.evidence["reason"] == "market_chase_limit"
        return
    assert new_command.payload["order_type"] == "sell"
    assert new_command.payload["sl"] == "1.101300"
    if recovery == "requote":
        samples[0]["quote"] = "1.08969"
        original = new_command
        quote = {**acct.snapshot["quotes"]["EURUSD"], "bid": "1.08969", "ask": "1.08979"}
        acct.snapshot = {**acct.snapshot, "quotes": {**acct.snapshot["quotes"], "EURUSD": quote}}
        assert bridge.dispatch(db, acct, 1) is None
        assert original.state == "expired" and original.generation is None
        management.tick(db, acct)
        new_command = db.scalar(select(m.Command).where(m.Command.plan_id == approved["id"], m.Command.state == "accepted"))
        assert new_command.id != original.id and new_command.payload["sl"] == original.payload["sl"]
    frame = bridge.dispatch(db, acct, 1)
    assert frame["command_id"] == new_command.id
    assert bridge.dispatch(db, acct, 1) is None


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("trigger", ["intrabar", "close"])
@pytest.mark.parametrize("protect_fill", [False, True])
def test_v2_capture_order(capture_setup, monkeypatch, side, trigger, protect_fill):
    capture_order(capture_setup, monkeypatch, side, trigger, protect_fill)


@pytest.mark.parametrize("side",["buy","sell"])
@pytest.mark.parametrize("trigger",["intrabar","close"])
@pytest.mark.parametrize("stop",["formula","fixed"])
def test_independent_stop(capture_setup,monkeypatch,side,trigger,stop):
    _,frame,_=capture_order(capture_setup,monkeypatch,side,trigger,False,stop=stop)
    assert Decimal(frame["payload"]["sl"])==Decimal("1.08500" if side=="buy" else "1.11500")


@pytest.mark.parametrize("side",["buy","sell"])
@pytest.mark.parametrize("trigger",["intrabar","close"])
@pytest.mark.parametrize("offset", [dict(enabled=False),dict(enabled=True,period=14,multiplier="0.3"),
                                    dict(enabled=True,period=20,multiplier="0.5")])
def test_offset_command_and_evidence(capture_setup,monkeypatch,side,trigger,offset):
    db, *_ = capture_setup
    plan, frame, _ = capture_order(capture_setup,monkeypatch,side,trigger,False,stop="fixed",offset=offset)
    history = service.plan_view(db, plan)["timeline"]
    proof, = [item["payload"]["entry_buffer"] for item in history if item["kind"]=="command_accepted"]
    assert proof["side"]==side and proof["enabled"]==offset["enabled"]
    if offset.get("period")==20:
        assert proof["evidence"]["period"]==20 and proof["evidence"]["run_id"]=="atr-20"
    padding = Decimal({None:"0",14:"0.0003",20:"0.0004"}[offset.get("period")])
    expected = Decimal(proof["base"]) + (padding if side=="buy" else -padding)
    assert Decimal(proof["threshold"])==expected
    if trigger=="intrabar":
        assert Decimal(frame["payload"]["price"])==expected
    assert Decimal(frame["payload"]["sl"])==Decimal("1.08500" if side=="buy" else "1.11500")


@pytest.mark.parametrize("change", ["history", "high", "close", "open", "unconfirmed"])
@pytest.mark.parametrize("offset", [dict(enabled=False), dict(enabled=True, period=14, multiplier="0.3")])
def test_capture_ref_revision_blocks_dispatch(capture_setup, monkeypatch, offset, change):
    _, cmd, _ = capture_order(capture_setup, monkeypatch, "sell", "intrabar", False,
                              stop="fixed", offset=offset, revision=change)
    assert cmd.generation is None and cmd.state == "rejected"
    assert cmd.result["code"] == "SOURCE_BINDING_CHANGED"


def test_untriggered_capture_projects_only_the_entry_buffer(capture_setup, monkeypatch):
    from alerts.trading import market_decisions, schemas
    db, acct, *_ = capture_setup
    plan, _, at = capture_order(capture_setup, monkeypatch, "sell", "intrabar", False,
                                stop="fixed", offset={"enabled": False})
    step = schemas.PlanSpec.model_validate(db.get(m.Revision, (plan.id, 1)).spec).steps[0]
    monkeypatch.setattr(market_decisions.settings, "oms_compute_pairs", {f"{acct.id}:EURUSD"})
    proof = dict(enabled=False, base="1.09000", side="sell", threshold="1.09000")
    market_decisions.close_result(db, acct, plan, step, step.condition.capture, at, at+1000,
        {"bar": dict(start=at-14400000, end=at, close="1.10000")}, "1.09000", None,
        entry_buffer=proof, unrelated="private")
    checked, = [e["payload"] for e in service.plan_view(db, plan)["timeline"] if e["kind"]=="market_close_checked"]
    assert checked["outcome"] == "no_cross" and checked["entry_buffer"] == proof
    assert "evidence" not in checked and "unrelated" not in checked


def capture_order(capture_setup, monkeypatch, side, trigger, protect_fill, add=None, *,
                  workflow=False, stop=None, offset=None, revision=None, guard=None):
    from alerts.trading import capture_management, entry_preparation, entry_signal, inputs
    from alerts.trading.candle_capture import capture_period
    from test_trading_entry_modes import start_deferred

    db, acct, prior, old, samples, _ = capture_setup
    old.state = "expired"
    db.get(m.Plan, prior["id"]).state = "archived"
    db.flush()
    at = now_ms()
    start, end = capture_period(at, "H4", "ny17")
    for module in (management, capture_management, entry_preparation):
        monkeypatch.setattr(module, "now_ms", lambda: at)
    body = deepcopy(prior["spec"])
    body["schema_version"] = 2
    step = body["steps"][0]
    step["module"] = "entry"
    if stop:
        from alerts import runtime_health
        from alerts.storage import Preference
        from alerts.trading import candle_stop
        from alerts.trading.schemas import MarketBinding
        from test_trading_candle_initial import POLICY
        role=db.get(Preference,runtime_health.key("trading_management"))
        role.value={**role.value,"watermark":{"workflow":9 if offset else 8}}
        sl="1.08500" if side=="buy" else "1.11500"
        if stop=="formula":
            source=step["condition"]["capture"]
            binding=MarketBinding(**{k:source[k] for k in ("composite_id","revision_id","calendar")},history_version_id="history")
            monkeypatch.setattr(candle_stop,"binding",lambda *a,**kw:binding)
            monkeypatch.setattr(candle_stop,"resolve",lambda *a,**kw:dict(sl=sl))
            step["initial_stop_v1"]=dict(POLICY,shift=1)
        else:
            step["capture_fixed_sl"]=sl
    step["intent"].update(order_type=side+"_stop", entry_policy="candle_capture_v2")
    step["condition"]["capture"].update(trigger=trigger, max_chase_atr="0.3", protect_fill=protect_fill)
    sample = samples[0]
    sample.update(observed_at=at, reference_start=start-14_400_000, reference_end=start,
                  current_bar_start=start, current_bar_end=end)
    sample["reference_bar"].update(complete=True)
    if offset:
        step["condition"]["capture"].update(entry_offset_v1=offset)
        sample["reference_bar"].update(start=start-14_400_000,end=start,close="1.10000",open="1.10010")
        if offset.get("period")==20:
            sample.update(offset_atr="0.00080",offset_evidence=entry_signal.offset_evidence(dict(
                bar=sample["reference_bar"],algorithm="talib",input_revision=1,run_id="atr-20"),20))
    acct.snapshot = {**acct.snapshot, "split_pending_expiry_v1": True}
    if trigger == "close":
        monkeypatch.setattr(entry_signal, "verify_source", lambda *args: {})
        monkeypatch.setattr(entry_signal, "periods", lambda db, src, left, right: iter(
            [(start-14400000, start)] if right == start else [(start, at+1)]))
        def read_bar(db, source, left, **kwargs):
            bar = dict(start=left, end=start if left != start else at+1, complete=True,
                       source_confirmed=True, high="1.09900" if side == "buy" else "1.10500",
                       low="1.09800" if side == "buy" else "1.10100", close="1.10000")
            period=kwargs.get("atr_period",14)
            return {"bar": bar, "atr": "0.00080" if period==20 else "0.00100", "history_revision": 1,
                    "algorithm":"talib","run_id":f"atr-{period}","input_revision":1,"revision_id":sample["revision_id"]}
        monkeypatch.setattr(inputs, "candle_capture_bar", read_bar)
    if guard:
        body["steps"].append(guard)
    if add:
        body.update(entry_deadline=at+60000, add_deadline=at+3600000, max_adds=5,
                    group_budget_usd="100", max_account_risk_usd="150")
        body["steps"].append(add)
    if workflow:
        body.update(entry_deadline=at+86400000, expires_at=at+30*86400000, max_account_risk_usd="300")
        step["intent"].update(sizing="fixed_lots_v1", max_loss_usd="150")
    draft = service.save_plan(db, acct, SavePlan(account_id=acct.id, expected_version=0,
        idempotency_key="preview-capture", spec=body))
    plan = db.get(m.Plan, draft["id"])
    preview = service.preview(db, acct, plan)
    assert not preview["issues"]
    estimate = preview["steps"][0]
    assert estimate["estimated_at"] == at and estimate["reference_end"] == start
    if workflow:
        from types import SimpleNamespace

        from alerts.trading import schemas as sch
        from alerts.trading import workflow_actions as wa
        ctx=SimpleNamespace(session="local",agent_id="mobile-session",workflow=True)
        token=wa.preview(db,acct,plan,ctx)["activation"]
        q=sch.ApproveAndStart(account_id=acct.id,plan_id=plan.id,version=1,
            digest=draft["digest"],idempotency_key="workflow-capture",**{k:token[k] for k in ("token","expires")})
        approved=wa.start(db,acct,q,ctx)
    else:
        if stop:
            assert estimate["stop"]==sl
        else:
            assert Decimal(estimate["lots"]) == Decimal("0.04")
            assert Decimal(estimate["worst_risk"]) == Decimal("47.2" if trigger == "close" else "46.4")
        sample["reference_end"] -= 1
        waiting = entry_preparation.review(db, acct, plan)
        assert not waiting["issues"] and waiting["steps"][0]["estimate_unavailable"] == "ANALYSIS_INPUT_PENDING"
        assert waiting["digest"] == preview["digest"] == draft["digest"]
        assert not db.scalar(select(m.Command).where(m.Command.plan_id == plan.id))
        approved = entry_preparation.approve(db, acct, ApprovePlan(account_id=acct.id, plan_id=plan.id,
            version=1, digest=draft["digest"], idempotency_key="approve-capture-preview"))
        sample["reference_end"] = start
        start_deferred(db, acct, approved)
    monkeypatch.setattr(management, "now_ms", lambda: at+1000)
    monkeypatch.setattr(capture_management, "now_ms", lambda: at+1000)
    if workflow:
        acct.snapshot=dict(acct.snapshot,broker_online=False)
        management.tick(db,acct)
        assert not db.scalar(select(m.Command).where(m.Command.plan_id==plan.id))
        acct.snapshot=dict(acct.snapshot,broker_online=True)
    management.tick(db, acct)
    state = db.get(m.ConditionState, (approved["id"], 1, "entry"))
    cmd = db.scalar(select(m.Command).where(m.Command.plan_id == approved["id"]))
    assert cmd, state.evidence
    assert cmd.payload["order_type"] == (side if trigger == "close" else side+"_stop")
    assert (Decimal(cmd.payload["sl"]) < Decimal(cmd.payload["price"])) == (side == "buy")
    if revision:
        if revision == "history":
            sample["history_revision"] = "source-v2"
        elif revision == "unconfirmed":
            sample["reference_bar"]["source_confirmed"] = False
        else:
            sample["reference_bar"][revision] = "1.10030"
        assert not bridge.dispatch(db, acct, 1)
        return plan, cmd, at
    frame = bridge.dispatch(db, acct, 1)
    assert frame["command_id"] == cmd.id
    return plan, frame, at



@pytest.mark.parametrize("side,initial,target,better", [
    ("buy", "1.01", "1.02", "1.03"), ("sell", "1.03", "1.02", "1.01")])
def test_once_protection_preserves_tighter_stop_and_confirms_receipt(monkeypatch, side, initial, target, better):
    from types import SimpleNamespace as NS

    from alerts.trading import capture_management as cm

    emitted = []
    monkeypatch.setattr(cm, "event", lambda *args, **kw: emitted.append(args[2]))
    step = NS(id="entry", intent=NS(order_type=side+"_stop"), condition=NS(capture=NS()))
    args = (NS(get=lambda *_: NS(state="succeeded", version=1, id="cmd")), NS(snapshot={}),
            NS(id="p", approved_version=1), NS(schema_version=2), step)
    state = dict(fill_checked=True, initial_sl=initial, protection_sl=target)
    assert not cm._protect(*args, state, dict(ticket="t", sl=better), 10)
    assert state["protection_status"] == "no_improvement"
    state.update(protection_command_id="cmd", protection_status="sent", confirmed_sl=target)
    for sl in (target, better):
        assert not cm._protect(*args, state, dict(ticket="t", sl=sl), 11)
        assert state["protection_status"] == "done"
    assert emitted == ["capture_protection_noop", "capture_protected"]
    assert not cm._protect(*args, state, dict(ticket="t", sl=initial), 12)
    assert state["status"] == "needs_review"


@pytest.mark.parametrize("breakout", [True, False])
def test_roll_aborted_by_breakout_cancels_original_ticket(pending_capture, monkeypatch, breakout):
    from alerts.trading import entry_preparation

    db, acct, plan, order, sample, at = pending_capture
    sample.update(reference_start=at, entry="1.088000", initial_sl="1.100300")
    management.tick(db, acct)
    state = db.get(m.ConditionState, (plan.id, 1, "entry"))
    assert Decimal(state.evidence["entry"]) == Decimal(order["open_price"])
    assert state.evidence["pending_update"]["entry"] == "1.088000"
    if breakout:
        state.evidence = {**state.evidence, "frozen_trigger": {"source": sample}}
    monkeypatch.setattr(entry_preparation, "prepared", lambda *args: True)
    modify = db.get(m.Command, state.evidence["update_command_id"])
    modify.state, modify.result = ("expired", {"code": "CAPTURE_TRIGGERED"}) if breakout else ("rejected", {})
    from alerts.trading import capture_management as cm
    spec = PlanSpec.model_validate(db.get(m.Revision, (plan.id, 1)).spec)
    assert cm.process(db, acct, plan, spec, spec.steps[0])
    cancel = db.get(m.Command, state.evidence["cancel_command_id"])
    assert cancel.payload["ticket"] == order["ticket"] and cancel.payload["action"] == "cancel"


def test_protection_not_dispatched_reuses_frozen_target(monkeypatch):
    from types import SimpleNamespace as NS

    from alerts.trading import capture_management as cm

    rejected = NS(id="old", state="rejected", generation=None, result={"code": "PROTECTION_DISTANCE"})
    monkeypatch.setattr(cm, "_action_for_ticket", lambda *a, **kw: kw)
    def enqueue(*args, **kwargs):
        assert args[-2]["sl"] == "1.10000" and args[-1].endswith(":old")
        return NS(id="retry")
    monkeypatch.setattr(cm, "_enqueue", enqueue)
    step = NS(intent=NS(order_type="sell_stop"), condition=NS(capture=NS()))
    state = dict(fill_checked=True, initial_sl="1.10200", protection_sl="1.10000", trigger_bar_start=1,
                 protection_command_id="old", protection_status="sent")
    assert cm._protect(NS(get=lambda *_: rejected), NS(snapshot={}), NS(), NS(schema_version=2, expires_at=100),
                       step, state, dict(ticket="t", sl="1.10200"), 10)
    assert state["protection_command_id"] == "retry"


@pytest.mark.parametrize("side", ["sell", "buy"])
@pytest.mark.parametrize("daily", ["breakout", "limit"])
@pytest.mark.parametrize("expiry", [True, False])
def test_capture_then_daily_order(capture_setup, monkeypatch, tmp_path, side, daily, expiry):
    from alerts.trading import capture_management, market_basis, supervision
    from alerts.trading import scale_engine as engine
    from alerts.trading import schemas as s
    from test_trading_revisions import quote
    from test_trading_scale import bar, step

    from adapters.mt4.agent.mock import MockTerminal

    db, acct, prior, _, _, _ = capture_setup
    source = prior["spec"]["steps"][0]["condition"]["capture"]
    monkeypatch.setattr(
        market_basis,
        "sources",
        lambda *a: {"EURUSD": {k: source[k] for k in ("composite_id", "revision_id", "calendar")}},
    )
    add = step(daily=daily, stop_at="1.07" if side == "sell" else "1.13", spacing="0.001")
    add.update(trigger="entry", requires_break_even=False)
    add["intent"]["order_type"] = side
    plan, frame, at = capture_order(capture_setup, monkeypatch, side, "close", False, add)
    terminal = MockTerminal(tmp_path / "capture-scale.db", acct.snapshot)
    try:
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(terminal.execute(frame)))
        snap = terminal.snapshot()
        snap.update(sequence=acct.sequence + 1, captured_at=now_ms())
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        day = at + 61000
        for module in (management, capture_management, engine, bridge, service, supervision):
            monkeypatch.setattr(module, "now_ms", lambda: clock)
        monkeypatch.setattr(
            engine, "market", lambda db, acct, *args: acct.snapshot["quotes"]["EURUSD"]
        )
        monkeypatch.setattr(engine, "prior", lambda *a: day - 60000)
        ref = bar(day - 60000)
        if side == "buy":
            ref.update(high="1.105", low="1.101", open="1.102", close="1.105")
        monkeypatch.setattr(
            engine, "candle_capture_bar", lambda *a, **kw: dict(bar=ref, atr="0.002")
        )
        monkeypatch.setattr(engine, "capture_period", lambda *a: (day - 86400000, day))
        # Keep quote coverage continuous across entry expiry and the next session.
        for clock in range(at + 2000, day, engine.FRESH_MS // 2):
            acct.snapshot["quotes"]["EURUSD"]["observed_at"] = clock
            acct.snapshot.update(captured_at=clock)
            acct.observed_at = clock
            management.tick(db, acct)
        clock = day + 1000
        monkeypatch.setattr(engine, "capture_period", lambda *a: (day, day + 86400000))
        quote(
            acct,
            {
                ("buy", "limit"): "1.105",
                ("buy", "breakout"): "1.103",
                ("sell", "limit"): "1.095",
                ("sell", "breakout"): "1.097",
            }[side, daily],
        )
        acct.snapshot["quotes"]["EURUSD"]["observed_at"] = day + 1000
        acct.snapshot.update(
            captured_at=day + 1000, pending_expiry_v1=expiry, split_pending_expiry_v1=expiry
        )
        acct.observed_at = day + 1000
        db.flush()
        management.tick(db, acct)
        state = engine.fact(db, plan, "pyramid").evidence
        if not expiry:
            assert state.get("reason") == "PENDING_EXPIRY_UNVERIFIED", state
            assert not db.scalar(
                select(m.Command.id).where(
                    m.Command.plan_id == plan.id, m.Command.id != frame["command_id"]
                )
            )
            return
        assert state.get("command"), state
        result = bridge.dispatch(db, acct, 1)
        assert result, db.get(m.Command, state["command"]).result
        payload = result["payload"]
        assert payload["order_type"] == side + ("_stop" if daily == "breakout" else "_limit")
        assert payload["pending_until"] == (at + 3600000) // 60000 * 60000
        assert Decimal(payload["lots"]) == Decimal("0.1")
    finally:
        terminal.close()


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("lose_receipt", [False, True])
@pytest.mark.parametrize("carry_guard", [False, True])
def test_workflow_capture_handoff(capture_setup, monkeypatch, tmp_path, side, lose_receipt, carry_guard):
    from time import monotonic

    from alerts.capabilities.actions import build_registry
    from alerts.capabilities.context import CallContext
    from alerts.trading import capture_management, inputs, market_basis
    from alerts.trading import schemas as s
    from test_trading_revisions import quote

    from adapters.mt4.agent.mock import MockTerminal

    db, acct, prior, _, _, _ = capture_setup
    source = prior["spec"]["steps"][0]["condition"]["capture"]
    monkeypatch.setattr(
        market_basis,
        "sources",
        lambda *a: {"EURUSD": {k: source[k] for k in ("composite_id", "revision_id", "calendar")}},
    )
    plan, frame, at = capture_order(capture_setup, monkeypatch, side, "close", True, workflow=True)
    assert Decimal(frame["payload"]["lots"]) == Decimal(".10")
    terminal = MockTerminal(tmp_path / "workflow.db", acct.snapshot, broker_time="2026.12.21 10:00:00")

    registry = build_registry()
    ctx = CallContext("workflow-reader", "fixture", frozenset({"trading:read"}), "test", monotonic() + 60)
    db.add(m.Grant(agent_id=ctx.agent_id, account_id=acct.id, write=False))
    db.flush()

    def read(name, **params):
        cap = registry.resolve(name, ctx.scopes)
        return cap.handler(ctx, cap.input_model(account_id=acct.id, **params), db)

    def compare_workflow(expected_positions):
        from alerts.trading import workflow

        with monkeypatch.context() as clock:
            stamp = now_ms()
            clock.setattr(workflow, "now_ms", lambda: stamp)
            listing = workflow.page(db, acct)
            mobile = service.state(db, acct, workflow_view=True)
            mcp = read("trading_plan_summary")
            detail = service.plan_view(db, plan)["workflow"]
            assert detail["positions"] == expected_positions
            assert detail["as_of"] == stamp
            for page in (mobile, listing, mcp):
                assert page["page"]["counts"] == listing["page"]["counts"]
                assert page["page"]["watching_total"] == listing["page"]["counts"]["watching"]
                item = next(p for p in page["plans"] if p["id"] == plan.id)
                if page is not mcp:
                    assert item["workflow"] == detail
            comparison = workflow.mcp_view({"workflow": detail})["workflow"]
            assert next(p for p in mcp["plans"] if p["id"] == plan.id)["workflow"] == comparison
            assert read("trading_get_plan", plan_id=plan.id)["workflow"] == comparison
            assert not comparison["controls_enabled"] and detail["controls_enabled"]

    def confirm(frame):
        receipt = terminal.execute(frame)
        assert receipt["state"] == "succeeded", receipt
        bridge.receipt(db, acct, acct.generation, s.Receipt.model_validate(receipt))
        snap = terminal.snapshot()
        snap.update(sequence=acct.sequence + 1, captured_at=now_ms())
        bridge.sync(db, acct, acct.generation, s.Snapshot.model_validate(snap))
        db.flush()
        assert not acct.snapshot.get("reconcile_next_snapshot")
        # Keep the decision clock at least as recent as the confirmed broker snapshot.
        for module in (management, capture_management):
            monkeypatch.setattr(module, "now_ms", lambda: max(at + 1000, now_ms()))

    restarted = None
    try:
        confirm(frame)
        monkeypatch.setattr(capture_management, "fill_bar", lambda *a: at - 86400000)
        monkeypatch.setattr(
            "alerts.trading.candle_capture.capture_period", lambda *a: (at + 1, at + 14400001)
        )
        monkeypatch.setattr(
            inputs,
            "candle_capture_bar",
            lambda *a, **k: dict(
                bar=dict(
                    complete=True,
                    source_confirmed=True,
                    low="1.099",
                    high="1.101",
                    start=at - 86400000,
                    end=at - 72000000,
                ),
                atr="0.001",
                history_revision=1,
            ),
        )
        quote(acct, "1.104" if side == "buy" else "1.096")
        if carry_guard:
            with monkeypatch.context() as frozen:
                frozen.setattr("alerts.trading.candle_capture.capture_period", lambda *a: (at-86400000, at+1))
                management.tick(db, acct)
            assert not bridge.dispatch(db, acct, acct.generation)
        else:
            management.tick(db, acct)
            st = db.get(m.ConditionState, (plan.id, 1, "entry")).evidence
            guard = bridge.dispatch(db, acct, acct.generation)
            assert guard, (st.get("status"), st.get("reason"), st.get("protection_status"))
            assert guard["payload"]["action"] == "modify"
            confirm(guard)
            management.tick(db, acct)
            assert (
                db.get(m.ConditionState, (plan.id, 1, "entry")).evidence["protection_status"] == "done"
            )
        # Only the actual fill has the legacy, read-only protection projection.
        before_edit = service.plan_view(db, plan, with_broker_review=True)
        holding, = before_edit["managed_positions"]
        assert holding["original_fill_guard"]["version"] == 1
        assert holding["original_fill_guard"]["timeframe"] == before_edit["approved_spec"]["steps"][0]["condition"]["capture"]["timeframe"]
        if not carry_guard:
            assert holding["original_fill_guard"]["status"] == "done"
        from alerts.trading import scale_engine as engine
        from test_trading_handoff import prepare
        from test_trading_scale import bar, step

        pos = db.scalar(select(m.Position).where(m.Position.source_plan_id == plan.id))
        assert pos and Decimal(pos.remaining_lots) == Decimal(".10")
        add = step(
            ladder=["0.05"],
            total_lots="0.05",
            spacing="0.001",
            stop_at="1.07" if side == "sell" else "1.13",
            flatten=["flat"],
        )
        add["intent"]["order_type"] = side
        shared = dict(
            symbol="EURUSD",
            rule_version="v1",
            max_spread="0.00030",
            max_deviation="0.00020",
            max_loss_usd="150",
            position_step="p1",
        )
        protect = dict(
            id="be",
            module="protection",
            condition=dict(kind="at_or_above", source="mt4_r_v1", threshold="1"),
            intent=dict(shared, action="modify", sl_policy="entry_break_even_v1"),
        )
        flat = dict(
            id="flat",
            module="exit",
            trigger="p1",
            targets=["p1"],
            exit_scope="selected_positions",
            exit_window_seconds=300,
            condition=dict(kind="at_or_above", source="mt4_r_v1", threshold="2"),
            intent=dict(shared, action="close", close_remaining=True),
        )
        revised = dict(
            schema_version=2,
            title="V2",
            positions={"p1": pos.id},
            steps=[protect, add, flat],
            max_adds=1,
            max_account_risk_usd="300",
            group_budget_usd="180",
            expires_at=at + 30 * 86400000,
            add_deadline=at + 7 * 86400000,
        )
        quote(acct, "1.102" if side == "buy" else "1.098")
        monkeypatch.setattr(
            engine, "market", lambda db, acct, *a: acct.snapshot["quotes"]["EURUSD"]
        )
        monkeypatch.setattr(
            market_basis, "reference_quote", lambda db, acct, *a: acct.snapshot["quotes"]["EURUSD"]
        )
        monkeypatch.setattr(management, "now_ms", now_ms)
        q = prepare(db, acct, revised, pid=plan.id, version=1)
        service.apply_plan(db, acct, q)
        if carry_guard:
            quote(acct, "1.101" if side == "buy" else "1.099")
            management.tick(db, acct)
            guard = bridge.dispatch(db, acct, acct.generation)
            assert guard and guard["payload"]["action"] == "modify"
            confirm(guard)
            management.tick(db, acct)
            inherited = db.get(m.ConditionState, (plan.id, 2, "p1")).evidence["fill_guard"]
            assert inherited["state"]["protection_status"] == "done"
        quote(acct, "1.103" if side == "buy" else "1.094")
        management.tick(db, acct)
        be = bridge.dispatch(db, acct, acct.generation)
        assert be and be["payload"]["action"] == "modify"
        confirm(be)
        day = now_ms() - 1
        ref = bar(day - 60000)
        if side == "buy":
            ref.update(high="1.105", low="1.101", open="1.102", close="1.105")
        monkeypatch.setattr(
            engine, "market", lambda db, acct, *a: acct.snapshot["quotes"]["EURUSD"]
        )
        monkeypatch.setattr(engine, "capture_period", lambda *a: (day, day + 86400000))
        monkeypatch.setattr(engine, "prior", lambda *a: day - 60000)
        monkeypatch.setattr(
            engine, "candle_capture_bar", lambda *a, **k: dict(bar=ref, atr="0.002")
        )
        quote(acct, "1.103" if side == "buy" else "1.097")
        acct.snapshot.update(pending_expiry_v1=True, split_pending_expiry_v1=True)
        management.tick(db, acct)
        scale = bridge.dispatch(db, acct, acct.generation)
        assert scale, str(engine.fact(db, plan, "pyramid").evidence)
        assert Decimal(scale["payload"]["lots"]) == Decimal(".05")
        confirm(scale)
        snap = terminal.snapshot()
        added = next(o for o in snap["orders"] if o["ticket"] == scale["command_id"])
        added.update(status="position", order_type=side)
        added.pop("expiration", None)
        snap.update(sequence=acct.sequence + 1, captured_at=now_ms())
        from adapters.mt4.agent.journal import canonical

        with terminal.db:
            terminal.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
        monkeypatch.setattr(
            "alerts.trading.order_target.verified_fill_time", lambda *a, **kw: now_ms()
        )
        bridge.sync(db, acct, acct.generation, s.Snapshot.model_validate(snap))
        db.flush()
        compare_workflow(2)
        initial = read("trading_get_plan", plan_id=plan.id)
        assert initial["workflow"]["positions"] == 2
        projections = [item for item in initial["managed_positions"] if item.get("original_fill_guard")]
        if carry_guard:
            original, = projections
            assert original["position_id"] == pos.id
            assert original["original_fill_guard"] == dict(version=1, timeframe=holding["original_fill_guard"]["timeframe"], status="done")
        else:
            assert not projections
        assert Decimal(initial["workflow"]["remaining"]) == Decimal(".15")
        totals = []
        for i in range(2):
            quote(acct, "1.115" if side == "buy" else "1.085")
            if i == 0:
                management.tick(db, acct)
            else:
                # No state from the first worker, browser, or broker process is required.
                import os
                import subprocess
                import sys
                from pathlib import Path

                from sqlalchemy import create_engine
                from sqlalchemy.orm import Session

                db.flush()
                path = tmp_path / "oms.sqlite"
                path.with_suffix(".json").write_text(canonical(terminal.snapshot()))
                path.write_bytes(db.connection().connection.driver_connection.serialize())
                subprocess.run(
                    [sys.executable, str(Path(__file__).with_name("workflow_restart.py")),
                     str(path), acct.id, "lost" if lose_receipt else "confirmed"],
                    env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
                    timeout=30,
                    check=True,
                )
                restarted = Session(create_engine("sqlite:///" + str(path)))
                db = restarted
                acct = db.get(m.Account, acct.id)
                plan = db.get(m.Plan, plan.id)
                registry = build_registry()
            closing = bridge.dispatch(db, acct, acct.generation)
            assert closing, [
                (v.step_id, v.evidence.get("reason"), v.evidence.get("status"))
                for v in db.scalars(select(m.ConditionState).where(m.ConditionState.version == 2))
            ]
            assert closing["payload"]["action"] == "close"
            totals.append(Decimal(closing["payload"]["lots"]))
            if i == 0 and lose_receipt:
                assert terminal.execute(closing)["state"] == "succeeded"
                assert db.get(m.Command, closing["command_id"]).state == "dispatched"
            else:
                confirm(closing)
            db.expire_all()
            if i == 0:
                terminal.close()
                terminal = MockTerminal(tmp_path / "workflow.db", acct.snapshot, broker_time="2026.12.21 10:00:00")
                assert len(terminal.snapshot()["orders"]) == 1
                if lose_receipt:
                    assert not bridge.dispatch(db, acct, acct.generation)
                    continue
                compare_workflow(1)
                summary = read("trading_plan_summary")
                active = next(p for p in summary["plans"] if p["id"] == plan.id)
                assert active["workflow"]["positions"] == 1
                read("trading_plan_history")
        assert sorted(totals) == [Decimal(".05"), Decimal(".10")]
        management.tick(db, acct)
        assert plan.state == "completed" and not terminal.snapshot()["orders"]
        compare_workflow(0)
        assert not bridge.dispatch(db, acct, acct.generation)
        service.control_plan(
            db,
            acct,
            ControlPlan(
                account_id=acct.id,
                plan_id=plan.id,
                version=2,
                control="archive",
                idempotency_key="archive",
            ),
        )
        assert plan.state == "archived"
        assert all(p["id"] != plan.id for p in read("trading_plan_summary")["plans"])
        result = read("trading_get_plan", plan_id=plan.id)
        assert result["state"] == "archived" and result["approved_version"] == 2
        commands = result["commands"]
        assert {cmd["version"] for cmd in commands} == {1, 2}
        assert len({cmd["id"] for cmd in commands}) == len(commands) == 6
        assert all(cmd["state"] == "succeeded" for cmd in commands)
        history = read("trading_plan_history")
        rows = [row for row in history["items"] if row["plan_id"] == plan.id]
        assert len(rows) == 1 and rows[0]["order_count"] == 2, rows
        assert rows[0]["traded"] and rows[0]["archived_at"]
        assert len({order["ticket"] for order in rows[0]["orders"]}) == 2
        assert not bridge.dispatch(db, acct, acct.generation)
    finally:
        terminal.close()
        if restarted is not None:
            restarted.close()


def test_workflow_same_h4_input_reuses_confirmed_atr_for_sixty_seconds(database, monkeypatch):
    from alerts import fixed_indicators as jobs
    from alerts.composite_chart import chart_page
    from alerts.observed_indicators import OBSERVED
    from alerts.trading.inputs import confirmed_atr
    from test_fixed_indicators import add_tail, aggregates, drain, minute

    composite, revision, seam = populated(database, monkeypatch)
    start = seam + 600000
    at = start + 4800 * 60000
    add_tail(database, revision, [minute(t, volume="3") for t in range(start, at, 60000)], observed_at=at)
    aggregates(revision, "H4")
    with database.begin() as db:
        page = chart_page(db, composite, "H4", count=20, now=at)
        bar = next(b for b in reversed(page["bars"]) if b["end"] <= at)
        run = jobs.request(db, page, {"name":"ATR","params":{"period":14}}, stamp=bar["end"], input_policy=OBSERVED)
        ident = run.id
    drain(ident)

    def unexpected(*args, **kwargs):
        pytest.fail("Unchanged H4 input caused a second indicator calculation")

    monkeypatch.setattr(jobs, "calculate_inputs", unexpected)
    for second in range(61):
        with database.begin() as db:
            result = confirmed_atr(db, page, bar, bar["end"]+second*1000)
            assert result["run_id"] == ident and Decimal(result["atr"]) > 0
        assert not jobs.indicator_tick(ident,raise_errors=True)


@pytest.mark.parametrize("side", ["sell", "buy"])
def test_custom_close_capture_with_independent_fill_guard(capture_setup, monkeypatch, tmp_path, side):
    """One approved version from ATR20 close through a later H1 protection and final snapshot."""
    from datetime import UTC

    from alerts.storage import Preference
    from alerts.trading import (
        capture_management,
        inputs,
        managed_exit,
        market_basis,
        monthly,
        schemas,
    )
    from alerts.trading import workflow_actions as wa
    from test_trading_managed_exit import action
    from test_trading_revisions import quote

    from adapters.mt4.agent.mock import MockTerminal

    db, acct, prior, *_ = capture_setup
    source = prior["spec"]["steps"][0]["condition"]["capture"]
    mapping = {k: source[k] for k in ("composite_id", "revision_id", "calendar")}
    monkeypatch.setattr(market_basis, "sources", lambda *a: {"EURUSD": mapping})
    monkeypatch.setattr(monthly, "zone", lambda *a: UTC)
    policy = dict(mode="candle", start="immediate", once_at=1, offset=0, atr="0.3")
    guard = dict(id="guard", module="protection",
                 condition=dict(kind="protection_v1", source="managed_exit_v1",
                     managed_exit=dict(candle=dict(mapping, timeframe="H1"), protection=policy)),
                 intent=action("entry", action="modify", sl_policy="confirmed_trail_v1"))
    monkeypatch.setattr(managed_exit, "candles", lambda *a, **kw: [])
    plan, frame, at = capture_order(capture_setup, monkeypatch, side, "close", False, stop="fixed",
        offset=dict(enabled=True, period=20, multiplier="0.5"), guard=guard)
    assert db.get(Preference,wa.MINIMUM_FORMAT_KEY).value["minimum"] == 9
    with monkeypatch.context() as old_reader:
        old_reader.setattr(wa, "WORKFLOW_FORMAT", 8)
        with pytest.raises(RuntimeError, match="Unsupported OMS execution format"):
            wa.check_execution_format(db)
    wa.check_execution_format(db)
    assert frame["payload"]["order_type"] == side
    assert Decimal(frame["payload"]["sl"]) == Decimal("1.115" if side=="sell" else "1.085")
    terminal = MockTerminal(tmp_path / "combined.db", acct.snapshot, broker_time="2026.12.21 10:00:03")
    def confirm(frame):
        receipt = terminal.execute(frame)
        assert receipt["state"] == "succeeded", receipt
        bridge.receipt(db,acct,1,schemas.Receipt.model_validate(receipt))
        snap = terminal.snapshot()
        snap.update(sequence=acct.sequence+1, captured_at=now_ms())
        bridge.sync(db,acct,1,schemas.Snapshot.model_validate(snap))
    try:
        confirm(frame)
        bar = dict(start=at-3599500, end=at+500, high="1.10100", low="1.09900", complete=True, source_confirmed=True)
        for module in (management, capture_management):
            monkeypatch.setattr(module, "now_ms", lambda: max(at+1000, now_ms()))
        monkeypatch.setattr(managed_exit,"candles",lambda *a, **kw:[bar])
        monkeypatch.setattr(managed_exit,"scheduled_bars",lambda db,src,left,right:
            iter([(bar["start"],bar["end"])]) if left < bar["end"] <= right else iter(()))
        monkeypatch.setattr(inputs, "candle_capture_bar", lambda *a, **kw: dict(bar=bar,atr="0.00101"))
        quote(acct, "1.09600" if side=="sell" else "1.10400")
        plan.state = "paused_entries"
        management.tick(db,acct)
        modification = bridge.dispatch(db, acct, 1)
        assert modification and modification["payload"]["action"]=="modify", service.plan_view(db, plan)["rules"]
        assert modification["payload"]["sl"]==("1.10131" if side=="sell" else "1.09869")
        confirm(modification)
        db.flush()
        db.expire_all()
        management.tick(db,acct)
        assert not bridge.dispatch(db,acct,1)
        view = service.plan_view(db, plan)
        assert len(view["commands"]) == 2
        assert view["rules"][0]["state"] == "completed", (
            view["rules"],view["broker_review"],[c["result"] for c in view["commands"]],acct.snapshot.get("reconcile_next_snapshot"))
        history = view["timeline"]
        proof, = [e["payload"] for e in history if e["kind"]=="protection_frozen"]
        assert proof["atr_period"]==14 and proof["timeframe"]=="H1"
        opening, = [e["payload"]["entry_buffer"] for e in history if e["kind"]=="command_accepted"
                    and "entry_buffer" in e["payload"]]
        assert opening["period"]==20 and opening["multiplier"]=="0.5"
    finally:
        terminal.close()


def test_mcp_capture_draft_roundtrip_and_old_mobile_rewrite(capture_setup):
    from time import monotonic

    from alerts.capabilities.actions import build_registry
    from alerts.capabilities.context import CallContext, CapabilityError
    from alerts.trading import api

    db, acct, prior, *_ = capture_setup
    ctx = CallContext("capture-designer", "fixture", frozenset({"trading:read", "trading:write"}),
                      "test", monotonic()+60)
    registry = build_registry()
    db.add(m.Grant(agent_id=ctx.agent_id, account_id=acct.id, write=True))
    db.flush()

    def call(name, **params):
        cap = registry.resolve(name, ctx.scopes)
        return cap.handler(ctx, cap.input_model(account_id=acct.id, **params), db)

    spec = deepcopy(prior["spec"])
    spec.update(schema_version=2)
    entry = spec["steps"][0]
    entry["module"] = "entry"
    entry["intent"]["entry_policy"] = "candle_capture_v2"
    offset = dict(enabled=True, period=20, multiplier="0.5")
    entry["condition"]["capture"]["entry_offset_v1"] = offset
    draft = call("trading_save_plan", spec=spec, expected_version=0, idempotency_key="new-mcp-capture")
    detail = call("trading_get_plan", plan_id=draft["id"])
    assert detail["spec"]["steps"][0]["condition"]["capture"]["entry_offset_v1"] == offset
    assert not detail["approved_version"] and not detail["commands"]
    del entry["condition"]["capture"]["entry_offset_v1"]
    q = SavePlan(account_id=acct.id, plan_id=draft["id"], spec=spec, expected_version=draft["version"],
                 idempotency_key="old-mobile-edit")
    old = SimpleNamespace(opening_v3=True, opening_v2=True, workflow=True, entry_v2=True,
                          exit_v2=True, scale_v1=True, entry_editor=True, candle_stop_v1=True)
    with pytest.raises(CapabilityError) as exc:
        api.compatible_entry(old, service.save_plan)(db, acct, q)
    assert exc.value.code=="CLIENT_UPDATE_REQUIRED"
    assert db.get(m.Plan,draft["id"]).version == draft["version"]


@pytest.mark.parametrize("minutes", [1, 39, 45])
def test_sparse_h1_offset_preview_does_not_authorize_entry(monkeypatch, minutes):
    from alerts.capabilities.context import CapabilityError
    from alerts.trading import entry_signal, inputs, managed_exit, market_basis

    acct = SimpleNamespace(snapshot={"instruments": [{"symbol": "EURUSD"}]})
    q = SimpleNamespace(symbol="EURUSD", timeframe="H1", revision_id="r", period=20)
    source = dict(revision_id="r", composite_id="feed", calendar="utc0")
    bar = dict(start=0, end=3600000, time_closed=True, source_confirmed=True,
               complete=False, observed_minutes=minutes, high="1.10", low="1.09")
    monkeypatch.setattr(market_basis, "sources", lambda *a: {"EURUSD": source})
    monkeypatch.setattr(managed_exit, "candles", lambda *a: [bar])
    def read(db, binding, start, *, at, atr_period):
        assert (binding.timeframe, start, atr_period) == ("H1", 0, 20)
        return {"atr": "0.001"}
    monkeypatch.setattr(inputs, "candle_capture_bar", read)
    assert entry_signal.offset_preview(None, acct, q, 3600000)["atr"] == "0.001"
    with pytest.raises(CapabilityError):
        entry_signal.capture_levels(bar, "0.001", "sell", {})
    bar["session_conflict"] = True
    with pytest.raises(CapabilityError):
        entry_signal.offset_preview(None, acct, q, 3600000)
