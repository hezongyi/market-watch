from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from alerts import runtime_health
from alerts.capabilities.context import CapabilityError
from alerts.storage import Preference, now_ms
from alerts.trading import candle_stop, management, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.order_target import budget_entry
from sqlalchemy import select
from test_trading_commands import snapshot
from test_trading_entry_modes import pending_spec, prepare_deferred, start_deferred
from test_trading_management import roundtrip

from adapters.mt4.agent.mock import MockTerminal

pytest_plugins = ("test_trading_commands",)
POLICY = dict(kind="candle", shift=0, timeframe="H4", atr_period=14, atr_multiple="0.3")
SOURCE = s.MarketBinding(
    composite_id="C", revision_id="R", calendar="ny17", history_version_id="H", mapping_id="M"
)


def body():
    spec = pending_spec()
    first = spec["steps"][0]
    spec["steps"] = [first]
    first["initial_stop_v1"] = POLICY
    intent = first["intent"]
    intent.pop("sl")
    intent.update(
        entry_policy="candle_initial_v1", sizing="risk_budget_usd_v1", lots="0.1", max_loss_usd="10"
    )
    return spec


@pytest.mark.parametrize(
    "field,value",
    [
        ("shift", -1),
        ("shift", True),
        ("shift", 4),
        ("atr_multiple", "-1"),
        ("atr_period", 201),
        ("atr_period", 1),
        ("minimum_distance", "0"),
    ],
)
def test_reject(field, value):
    with pytest.raises(ValueError):
        s.CandleInitialStopV1.model_validate({**POLICY, field: value})


def test_plan_only():
    first = body()["steps"][0]
    with pytest.raises(ValueError):
        s.Action.model_validate(first["intent"])
    first["intent"]["sl"] = "1.1"
    with pytest.raises(ValueError):
        s.Step.model_validate(first)


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize(
    "distance,lots,risk",
    [(26, "0.03", "7.80"), (28, "0.03", "8.40"), (36, "0.02", "7.20"), (41, "0.02", "8.20")],
)
def test_sizing(side, distance, lots, risk):
    spec = s.PlanSpec.model_validate(body())
    step = spec.steps[0]
    step.intent.order_type = side + "_stop"
    step.intent.tp = None
    snap = snapshot()
    acct = SimpleNamespace(snapshot=snap.model_dump(), identity=snap.identity.model_dump())
    center = D("1.07")
    gap = D(distance - 6) / 10000
    bar = dict(high=center + gap, low=center - gap)
    sl = candle_stop.level(bar, side, "0.00001", "0.3", "0.002")
    terms = dict(price=str(center), order_type=side + "_stop", sl=sl)
    result = budget_entry(acct, spec, step, terms, now_ms())
    assert D(result["lots"]) == D(lots) and D(result["worst_risk"]) == D(risk)
    with pytest.raises(CapabilityError):
        budget_entry(acct, spec, step, {**terms, "sl": "1.07"}, now_ms())


def ready(db, acct, monkeypatch):
    heartbeat = db.get(Preference, runtime_health.key("trading_management"))
    heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 8}}
    monkeypatch.setattr(candle_stop, "binding", lambda *args, **kwargs: SOURCE)
    facts = dict(sl="1.10460", start=1, end=2, high="1.10400", low="1.10000", atr="0.002")
    monkeypatch.setattr(candle_stop, "resolve", lambda *args, **kwargs: dict(facts))
    monkeypatch.setattr(
        candle_stop.market_basis, "reference_quote", lambda *a, **kw: {"bid": "1.10000"}
    )
    approved = prepare_deferred(db, acct, body())
    start_deferred(db, acct, approved)
    management.tick(db, acct)
    return facts


def test_dynamic_entry(database, account_id, monkeypatch, tmp_path):
    terminal = MockTerminal(tmp_path / "dyn.db", snapshot().model_dump())
    with database.begin() as db:
        acct = service.account(db, account_id)
        facts = ready(db, acct, monkeypatch)
        assert db.get(Preference, "oms.minimum_workflow_format").value["minimum"] == 8
        assert db.scalar(select(m.Command)).payload["lots"] == "0.03"
        facts.update(sl="1.10560", high="1.10500")
    frame, _ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["lots"] == "0.02"
    assert frame["payload"]["sl"] == "1.10560"
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        commands = list(db.scalars(select(m.Command)))
        assert len(commands) == 2
        old = next(c for c in commands if c.id != frame["command_id"])
        assert old.state == "expired" and old.generation is None
        assert old.payload["lots"] == "0.03"
        new = db.get(m.Command, frame["command_id"])
        assert new.state == "succeeded" and new.payload == frame["payload"]
        assert new.request_id == "reprice:" + old.id
        accepted = {e.command_id: e.payload["stop_calculation"] for e in db.scalars(
            select(m.Event).where(m.Event.kind == "command_accepted"))}
        assert accepted[new.id]["sl"] == "1.10560"
        assert accepted[old.id]["sl"] == "1.10460"
        assert new.expires_at <= old.expires_at
        assert db.get(m.ConditionState, (old.plan_id, old.version, old.step_id)).evidence["entry_command_id"] == new.id


def tape(acct, seq, price="1.10000"):
    tick = [now_ms(), price, "1.10010"]
    acct.snapshot = {
        **acct.snapshot,
        "opening_tapes": {"EURUSD": dict(epoch="epoch", sequence=seq, ticks=[tick])},
        "captured_at": now_ms(),
    }


def test_resize(database, account_id, monkeypatch, tmp_path):
    terminal = MockTerminal(tmp_path / "dyn.db", snapshot().model_dump())
    with database.begin() as db:
        facts = ready(db, service.account(db, account_id), monkeypatch)
    frame, _ = roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        tape(acct, 1)
        facts.update(sl="1.10560", high="1.10500")
        management.tick(db, acct)
    cancel, _ = roundtrip(database, account_id, terminal)
    assert cancel["payload"]["ticket"] == frame["command_id"]
    with database.begin() as db:
        acct = service.account(db, account_id)
        tape(acct, 2)
        management.tick(db, acct)
    new, _ = roundtrip(database, account_id, terminal)
    assert new["payload"]["lots"] == "0.02"
    assert new["command_id"] != frame["command_id"]
    with database.begin() as db:
        acct = service.account(db, account_id)
        tape(acct, 3)
        facts.update(start=2, end=3, sl="1.10460", high="1.10400")
        management.tick(db, acct)
    second, _ = roundtrip(database, account_id, terminal)
    assert second["payload"]["ticket"] == new["command_id"]
    with pytest.raises(RuntimeError, match="crash"):
        with database.begin() as db:
            acct = service.account(db, account_id)
            tape(acct, 4)
            management.tick(db, acct)
            assert len(list(db.scalars(select(m.Command)))) == 5, db.scalar(select(m.ConditionState)).evidence
            raise RuntimeError("crash")
    with database.begin() as db:
        acct = service.account(db, account_id)
        tape(acct, 4)
        management.tick(db, acct)
    last, _ = roundtrip(database, account_id, terminal)
    assert last["payload"]["lots"] == "0.03"
    with database.begin() as db:
        timeline = service.plan_view(db, db.scalar(select(m.Plan)))["timeline"]
        records = {e["command_id"]: e["payload"]["stop_calculation"] for e in timeline
                   if e["kind"] == "command_accepted" and "stop_calculation" in e["payload"]}
        assert len(records) == 3
        for item in (frame, new, last):
            record = records[item["command_id"]]
            assert record["sl"] == item["payload"]["sl"]
            assert record["lots"] == item["payload"]["lots"]
            assert record["risk"] and record["limit"] and record["atr"]


@pytest.mark.parametrize("frame", ["H1", "H4", "D1"])
@pytest.mark.parametrize("shift", [0, 1, 2, 3])
@pytest.mark.parametrize("mult,period", [("0", 2), ("0.3", 14), ("0.3", 200)])
def test_reference_time_and_shared_samples(monkeypatch, frame, shift, mult, period):
    from alerts.trading import managed_exit

    start = 86400000 * 10
    n = {"D1": 24, "H4": 4, "H1": 1}[frame] * 3600000
    at = start + 5000
    bars = [
        dict(
            start=start - i * n,
            end=start - (i - 1) * n,
            high=str(10 + i),
            low="3",
            complete=True,
            source_confirmed=True,
        )
        for i in [3, 2, 1]
    ]
    calls = []
    db = SimpleNamespace(
        info={}, get=lambda *a: SimpleNamespace(target_dataset_id="data"), scalar=lambda *a: None
    )
    acct = SimpleNamespace(id="demo")
    monkeypatch.setattr(candle_stop, "binding", lambda *a: SOURCE)
    monkeypatch.setattr(candle_stop, "period", lambda *a: (start, start + n))
    monkeypatch.setattr(
        managed_exit,
        "scheduled_bars",
        lambda db, source, left, right: ((t, t + n) for t in range(left, right, n)),
    )
    monkeypatch.setattr(
        candle_stop.inputs, "confirmed_page", lambda *a: dict(bars=bars, input_revision=5)
    )

    def atr(db, source, left, at, atr_period):
        calls.append((left, atr_period))
        return dict(bar=bars[-1], atr="2", run_id="a")

    monkeypatch.setattr(candle_stop.inputs, "candle_capture_bar", atr)
    quote = dict(
        source_time=at - 2000,
        received_at=at - 1000,
        bid="7",
        ask="8",
        tradeable=True,
        connection_epoch=3,
    )
    live = dict(
        quote=quote,
        owned=True,
        received_at=at,
        connection_epoch=3,
        quote_age_ms=2000,
        received_age_ms=0,
        confirmed_tail_ready=True,
    )
    monkeypatch.setattr(candle_stop.inputs, "observation", lambda *a: (live, True))
    obs = dict(
        epoch=3, observed_at=at - 1000, minute=dict(start=start, end=start + 60000, close="7")
    )
    bar = dict(
        start=start,
        end=start + n,
        open="6",
        high="10",
        low="4",
        close="7",
        display_coverage_complete=True,
        session_conflict=False,
        segments=[dict(provisional_minutes=[obs])],
    )
    monkeypatch.setattr(
        candle_stop, "read_window", lambda *a, **kw: dict(bars=[bar], input_revision=6)
    )
    policy = s.CandleInitialStopV1(
        **dict(POLICY, timeframe=frame, shift=shift, atr_period=period, atr_multiple=mult)
    )

    def read(side, signal=None):
        return candle_stop.resolve(
            db, acct, "EURUSD", side, dict(tick_size="0.01"), policy, SOURCE, at, signal_at=signal
        )

    assert D(read("sell")["sl"]) == D(10 + shift) + D(mult) * 2
    assert D(read("buy")["sl"]) == D(3 if shift else 4) - D(mult) * 2
    for _ in range(50):
        assert D(read("sell")["sl"]) == D(10 + shift) + D(mult) * 2
    assert calls == ([(start - n, period)] if D(mult) else [])
    if shift == 0:
        assert D(read("sell", start)["sl"]) == D(6) + D(mult) * 2
        db.info.clear()
        obs["epoch"] = 4
        with pytest.raises(CapabilityError):
            read("sell")


@pytest.mark.parametrize("mode", ["missed", "gap", "epoch", "future"])
def test_replacement_cannot_chase(mode):
    from alerts.trading.candle_pending import verify_gap

    at = now_ms()
    tape = dict(epoch="a", sequence=3, ticks=[[at - 1, "1.103", "1.104"], [at, "1.1", "1.1001"]])
    prior = dict(epoch="a", sequence=1, stamp=at - 2)
    if mode == "gap":
        tape["sequence"] = 5
    if mode == "epoch":
        tape["epoch"] = "b"
    if mode == "future":
        tape["ticks"][0][0] = at + 1
    acct = SimpleNamespace(
        snapshot=dict(
            opening_tapes={"EURUSD": tape},
            quotes={"EURUSD": dict(bid="1.1", ask="1.1001", observed_at=at)},
        )
    )
    with pytest.raises(CapabilityError) as error:
        verify_gap(acct, body()["steps"][0]["intent"], prior, at)
    assert error.value.code == (
        "ENTRY_LEVEL_PASSED" if mode == "missed" else "CAPTURE_EVIDENCE_GAP"
    )


def test_legacy_client_and_live_account_cannot_submit_formula():
    from alerts.trading.api import compatible_entry
    from alerts.trading.entry_preparation import check_stop_account

    spec = s.PlanSpec.model_validate(body())
    q = SimpleNamespace(spec=spec, plan_id=None)
    ctx = SimpleNamespace(
        entry_editor=True,
        entry_v2=True,
        exit_v2=True,
        opening_v2=True,
        opening_v3=True,
        workflow=True,
        scale_v1=True,
    )

    def operation(*a):
        return True

    with pytest.raises(CapabilityError) as denied:
        compatible_entry(ctx, operation)(None, None, q)
    assert denied.value.code == "CLIENT_UPDATE_REQUIRED"
    ctx.candle_stop_v1 = True
    assert compatible_entry(ctx, operation)(None, None, q)
    with pytest.raises(CapabilityError) as denied:
        check_stop_account(SimpleNamespace(identity={"environment": "live"}), spec)
    assert denied.value.code == "DEMO_POLICY"


def test_cross_period_close_uses_only_prior_minutes(monkeypatch):
    from alerts.trading import managed_exit

    source = SimpleNamespace(timeframe="H4", revision_id="r", composite_id="c")
    rows = [
        dict(
            start=i,
            end=i + 60000,
            high="4",
            low="2",
            open="3",
            close="3",
            complete=True,
            session_conflict=False,
        )
        for i in range(0, 3600000, 60000)
    ]

    def page(db, key, frame, start, end, **kw):
        assert (frame, start, end) == ("M1", 0, 3600000)
        return {"bars": rows, "input_revision": 3}

    monkeypatch.setattr(candle_stop, "read_window", page)
    monkeypatch.setattr(
        managed_exit,
        "scheduled_bars",
        lambda *a: [(i, i + 60000) for i in range(0, 3600000, 60000)],
    )

    def sample():
        return candle_stop.forming(None, source, 0, 14400000, 3610000, 3600000, {})

    assert sample()["high"] == "4"
    rows.pop(3)
    with pytest.raises(CapabilityError):
        sample()


@pytest.mark.parametrize(
    "case", ["unknown", "manual", "same_lots", "late_snapshot", "gap", "crossed", "paused"]
)
def test_replace_barriers(database, account_id, monkeypatch, tmp_path, case):
    terminal = MockTerminal(tmp_path / "risk.db", snapshot().model_dump())
    try:
        with database.begin() as db:
            facts = ready(db, service.account(db, account_id), monkeypatch)
        original, _ = roundtrip(database, account_id, terminal)
        with database.begin() as db:
            acct = service.account(db, account_id)
            tape(acct, 1)
            if case == "manual":
                acct.snapshot["orders"][0]["sl"] = "1.10700"
            facts.update(sl="1.10470", high="1.10410")
            management.tick(db, acct)
            db.flush()
            if case == "manual":
                assert db.scalar(select(m.Plan)).state == "stopped"
                assert len(list(db.scalars(select(m.Command)))) == 1
                return
            if case == "unknown":
                cancel = db.scalar(select(m.Command).where(m.Command.id != original["command_id"]))
                cancel.state = "unknown"
                management.tick(db, acct)
                assert len(list(db.scalars(select(m.Command)))) == 2
                return
        cancellation, _ = roundtrip(database, account_id, terminal)
        assert cancellation["payload"]["action"] == "cancel"
        with database.begin() as db:
            acct = service.account(db, account_id)
            tape(acct, 5 if case == "gap" else 2)
            if case == "late_snapshot":
                acct.snapshot["captured_at"] = db.get(
                    m.Command, cancellation["command_id"]
                ).updated_at
            if case == "crossed":
                acct.snapshot["opening_tapes"]["EURUSD"]["ticks"][-1][1:] = ["1.10300", "1.10310"]
            if case == "paused":
                plan = db.scalar(select(m.Plan))
                plan.state = "paused_entries"
                db.merge(m.PlanControl(plan_id=plan.id, account_id=account_id, facts={}))
                db.flush()
            management.tick(db, acct)
            db.flush()
            opens = [c for c in db.scalars(select(m.Command)) if c.payload["action"] == "open"]
            if case == "paused":
                assert plan.state == "paused_entries"
                assert db.scalar(select(m.ConditionState)).evidence["reason"] == "entry_cancelled"
            if case == "same_lots":
                assert len(opens) == 2
                second = next(c for c in opens if c.id != original["command_id"])
                assert second.payload["lots"] == original["payload"]["lots"]
                assert second.payload["sl"] == "1.10470"
                assert second.payload["tp"] == original["payload"]["tp"]
                assert second.payload["pending_until"] == original["payload"]["pending_until"]
            else:
                assert len(opens) == 1
    finally:
        terminal.close()


def test_historical_stop_is_display_only(monkeypatch):
    from alerts import composite_chart
    from alerts.trading import broker_sessions

    def pending(*a, **kw):
        raise CapabilityError("ANALYSIS_INPUT_PENDING", "waiting")

    monkeypatch.setattr(candle_stop, "resolve", pending)
    monkeypatch.setattr(broker_sessions, "status", lambda *a: dict(phase="closed"))
    rows = [
        dict(
            start=n * 3600000,
            end=(n + 1) * 3600000,
            open="2",
            close="2",
            high="3",
            low="1",
            complete=False,
            time_closed=True,
            source_confirmed=True,
        )
        for n in range(18)
    ]
    monkeypatch.setattr(composite_chart, "chart_page", lambda *a, **kw: dict(bars=rows))
    db = SimpleNamespace(get=lambda *a: SimpleNamespace(seam=0))
    policy = s.CandleInitialStopV1(**dict(POLICY, timeframe="H1"))
    args = db, None, "EURUSD", "sell", dict(tick_size="0.01"), policy, SOURCE, 24 * 3600000
    sample = candle_stop.display_stop(*args)
    assert sample["historical"] and sample["pending"] and D(sample["sl"]) == D("3.6")
    with pytest.raises(CapabilityError):
        candle_stop.resolve(*args)
    monkeypatch.setattr(broker_sessions, "status", lambda *a: dict(phase="open"))
    with pytest.raises(CapabilityError):
        candle_stop.display_stop(*args)


@pytest.mark.parametrize("market", [False, True])
def test_preview_budget_matches_review(market):
    snap = snapshot()
    acct = SimpleNamespace(snapshot=snap.model_dump(), identity=snap.identity.model_dump())
    q = s.StopPreview(account_id="demo", symbol="EURUSD", revision_id="R", side="sell",
        initial_stop_v1=POLICY, sizing=dict(price="1.06700", lots="0.01", max_loss_usd="10",
        max_account_risk_usd="50", max_deviation="0.00020", market=market, dynamic=True,
        rule_version="v1"))
    evidence = dict(sl="1.07152", historical=True)
    result = candle_stop.preview_budget(acct, q, evidence, now_ms())
    assert result["historical"] and D(result["budget"]["lots"]) == D("0.01")
    assert D(result["budget"]["worst_risk"]) == D("4.72" if market else "4.52")
    assert "budget" not in evidence
    for terms in (dict(portions=3), dict(original_fraction="1/3"), dict(lots="0.02")):
        q.sizing.exits = [s.PreviewExit(**terms)]
        error = candle_stop.preview_budget(acct, q, evidence, now_ms())
        assert error["budget_reason"] and "budget" not in error
        if "portions" in terms:
            assert "0.03 手" in error["budget_error"]
    q.sizing.exits = []
    q.sizing.max_loss_usd = "1"
    blocked = candle_stop.preview_budget(acct, q, evidence, now_ms())
    assert "budget" not in blocked and blocked["budget_error"]


def test_atomic_reprice_and_restart(database, account_id, monkeypatch):
    from alerts.trading import bridge

    with database.begin() as db:
        facts = ready(db, service.account(db, account_id), monkeypatch)
        facts.update(sl="1.10560", high="1.10500")
        original = db.scalar(select(m.Command)).id
    with pytest.raises(RuntimeError, match="simulated crash"):
        with database.begin() as db:
            frame = bridge.dispatch(db, service.account(db, account_id), 1)
            assert frame["command_id"] != original
            raise RuntimeError("simulated crash")
    with database.begin() as db:
        assert [c.id for c in db.scalars(select(m.Command))] == [original]
        assert db.get(m.Command, original).state == "accepted"
        frame = bridge.dispatch(db, service.account(db, account_id), 1)
        assert frame["payload"]["lots"] == "0.02"
    with database.begin() as db:
        assert bridge.dispatch(db, service.account(db, account_id), 1) is None
        assert len(list(db.scalars(select(m.Command)))) == 2


def test_scale_deferred_stop_and_cursor():
    from alerts.trading import scale_math, scale_signals

    bar = dict(start=1, end=2, open="1", high="3", low="0.01", close="2")
    with pytest.raises(CapabilityError):
        scale_math.levels(bar, "1", 1, "breakout", D("0.01"))
    target = scale_math.levels(bar, "1", 1, "breakout", D("0.01"), defer_stop=True)
    assert "sl" not in target and D(target["price"]) == D("3.3")
    state = dict(daily=dict(day=1), resize_for=["daily",1], resize_cursor={"epoch":1})
    scale_signals.finish(state, "daily", 2, "EXPIRED")
    assert "resize_cursor" not in state and "resize_for" not in state


def test_unchanged_dynamic_order_avoids_repeated_dispatch(database, account_id, monkeypatch, tmp_path):
    """A burst of stable evidence must not cause any cancel/replacement or event churn."""
    from time import perf_counter

    from alerts.trading import bridge

    terminal = MockTerminal(tmp_path / "steady.db", snapshot().model_dump())
    try:
        with database.begin() as db:
            facts = ready(db, service.account(db, account_id), monkeypatch)
            facts.update(start=2, end=3)
        roundtrip(database, account_id, terminal)
        with database.begin() as db:
            samples = {e.kind: e.payload["stop_calculation"]["start"] for e in db.scalars(
                select(m.Event).where(m.Event.kind.in_(("command_accepted", "command_dispatched"))))}
            assert samples == {"command_accepted": 1, "command_dispatched": 2}
            acct = service.account(db, account_id)
            management.tick(db, acct)
            db.flush()
            baseline = list(db.scalars(select(m.Event.id)))
            elapsed = []
            for _ in range(50):
                start = perf_counter()
                management.tick(db, acct)
                assert bridge.dispatch(db, acct, 1) is None
                elapsed.append((perf_counter() - start) * 1000)
            db.flush()
            assert len(list(db.scalars(select(m.Command)))) == 1
            assert set(db.scalars(select(m.Event.id))) == set(baseline)
            print("stable mock cycles=50 replacement=0 p95_ms=%.2f" % sorted(elapsed)[47])
    finally:
        terminal.close()


def test_stop_illustration_without_provisional_m1_is_not_execution_evidence(monkeypatch):
    bar = dict(start=0, end=14400000, open="1.0685", low="1.068", high="1.069", source_confirmed=True,
               observed_minutes=38, display_coverage_complete=False, session_conflict=False)
    monkeypatch.setattr(candle_stop, "read_window", lambda *a, **kw: dict(bars=[bar], input_revision=8))
    source = SimpleNamespace(composite_id="feed", revision_id="r", timeframe="H4")
    sample = dict(value="1.070", observed_at=2399000, source_time=2398000)
    args = None, source, 0, bar["end"], 2400000, None, sample
    result = candle_stop.forming(*args, illustration=True)
    assert result["high"] == "1.070" and result["low"] == "1.068"
    assert result["open"] == bar["open"] and result["close"] == sample["value"]
    assert D(candle_stop.level(result, "sell", "0.00001", "0.3", "0.001908986")) == D("1.07058")
    assert D(candle_stop.level(result, "buy", "0.00001", "0.3", "0.001908986")) == D("1.06742")
    with pytest.raises(CapabilityError):
        candle_stop.forming(*args)
    bar["session_conflict"] = True
    with pytest.raises(CapabilityError):
        candle_stop.forming(*args, illustration=True)
