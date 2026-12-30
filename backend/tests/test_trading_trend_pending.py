"""Rolling trend entries must not inherit close-market or capture semantics."""

from decimal import Decimal

import pytest
from alerts.trading import (
    entry_preparation,
    entry_signal,
    inputs,
    managed_exit,
    references,
    templates,
)
from alerts.trading.schemas import PlanSpec
from pydantic import ValidationError
from test_trading_entry_modes import account_id as account_id
from test_trading_entry_modes import pending_spec
from test_trading_mcp import trading_client as trading_client
from test_trading_postgres import pg as pg


def rolling_spec(kind="sell_stop", **policy):
    body = pending_spec()
    first = body["steps"][0]
    first["intent"].update(order_type=kind)
    if kind.startswith("buy"):
        first["intent"].update(sl="1.06000", tp="1.12000")
    first["condition"] = dict(
        kind="price_signal",
        source="price_signal_v1",
        signal=dict(
            direction="above" if kind in ("buy_stop", "sell_limit") else "below",
            basis="trend",
            timeframe="H4",
            composite_id="test",
            revision_id="rev",
            calendar="ny17",
            multiplier="0.3",
            points=[
                dict(start=1, field="price", price="1.07000"),
                dict(start=5, field="price", price="1.06800"),
            ],
            trend_pending_v1={"missed": "wait", **policy},
        ),
    )
    return body


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("buy_limit", "1.06690"),
        ("sell_stop", "1.06690"),
        ("sell_limit", "1.06810"),
        ("buy_stop", "1.06810"),
    ],
)
def test_rolling_projection(monkeypatch, kind, expected):
    spec = PlanSpec.model_validate(rolling_spec(kind))
    assert entry_preparation.rule_format(spec) == 11
    step = spec.steps[0]
    source = step.condition.signal
    bars = [
        dict(
            start=i,
            end=i + 1,
            high="1.08",
            low="1.06",
            close="1.07",
            source_confirmed=True,
            complete=True,
        )
        for i in range(1, 6)
    ]
    monkeypatch.setattr(managed_exit, "check_latest_period", lambda *_: None)
    monkeypatch.setattr(
        inputs, "candle_capture_bar", lambda *a, **kw: dict(bar=bars[-1], atr="0.002")
    )
    rule = {"tick_size": "0.00001"}
    result = entry_signal.rolling_target(None, source, bars, 6, rule)
    assert Decimal(result["price"]) == Decimal(expected)
    assert Decimal(result["line"]) == Decimal("1.06750")
    assert entry_signal.next_close(None, step, 6, 100) is None
    assert "滚动挂单" in entry_signal.summary(spec.model_dump())["text"]
    assert (
        Decimal(
            entry_signal.rolling_target(
                None, source.model_copy(update={"multiplier": None}), bars, 6, rule
            )["offset"]
        )
        == 0
    )


def test_invalid_rolling_combinations():
    for kind, policy in [
        ("sell", {}),
        ("buy_limit", dict(missed="chase", max_chase_r="0.2", window_minutes=5)),
        ("buy_stop", dict(missed="chase")),
        ("sell_stop", dict(window_minutes=5)),
    ]:
        with pytest.raises(ValidationError):
            PlanSpec.model_validate(rolling_spec(kind, **policy))
    for update in [
        dict(direction="above"),
        dict(trend_pending_v1=None),
        dict(max_chase_atr="2"),
        dict(
            trend_pending_v1=dict(
                missed="wait",
                invalidation=dict(price="1.12", direction="above", confirmation="close"),
            )
        ),
    ]:
        body = rolling_spec()
        body["steps"][0]["condition"]["signal"].update(update)
        with pytest.raises(ValidationError):
            PlanSpec.model_validate(body)


def test_rolling_template_and_independent_invalidation():
    body = rolling_spec(
        missed="chase",
        max_chase_r="0.2",
        window_minutes=5,
        invalidation=dict(price="1.12000", direction="above", confirmation="close", timeframe="D1"),
    )
    spec = PlanSpec.model_validate(body)
    assert {b["timeframe"] for b in references.bindings(spec.model_dump())} == {"H4", "D1"}
    recipe = templates.recipe(spec, [])
    shape = recipe["steps"][0]["condition"]["entry_shape"]
    assert shape["trend_pending_v1"] == {"missed": "wait"}
    templates.verify_instance(recipe, spec.steps)


@pytest.mark.parametrize("kind,risk", [("sell_stop", "5.16"), ("sell", "5.56")])
def test_rolling_budget(kind, risk):
    from types import SimpleNamespace

    from alerts.capabilities.context import CapabilityError
    from alerts.trading.order_target import budget_entry
    from test_trading_commands import snapshot

    body = rolling_spec()
    body["max_account_risk_usd"] = "50"
    body["steps"][0]["intent"].update(
        sizing="risk_budget_usd_v1",
        lots="1",
        max_loss_usd="15",
        max_deviation="0.00020",
        price="1.06583",
        sl="1.06833",
        tp="1.04",
    )
    spec = PlanSpec.model_validate(body)
    step = spec.steps[0]
    snap = snapshot().model_dump()
    snap["history"] = [dict(symbol="EURUSD", status="closed", commission="-8", lots="1")]
    snap["orders"] = [
        dict(
            symbol="EURUSD",
            ticket=1,
            order_type="buy",
            open_price="1.10",
            sl="1.05624",
            lots="0.01",
        )
    ]
    acct = SimpleNamespace(snapshot=snap, identity=snap["identity"])
    payload = dict(step.intent.model_dump(), order_type=kind)
    result = budget_entry(acct, spec, step, payload, snap["captured_at"])
    assert Decimal(result["worst_risk"]) == Decimal(risk)
    assert Decimal(result["available"]) == Decimal("6.24")
    assert result["limiting_factor"] == "account"
    with pytest.raises(CapabilityError, match="止盈"):
        budget_entry(acct, spec, step, dict(payload, tp="1.07"), snap["captured_at"])


@pytest.mark.parametrize("scenario", ["replace", "fill", "wide", "stale", "retry", "unknown", "gap", "late_gap"])
def test_fixed_roll_cancel_barrier(database, account_id, tmp_path, monkeypatch, scenario):
    from alerts.storage import now_ms
    from alerts.trading import models as m
    from alerts.trading import pending_entry, service, trend_pending
    from alerts.trading.order_target import entry_command
    from test_trading_commands import snapshot
    from test_trading_entry_modes import activate_pending, roundtrip

    from adapters.mt4.agent.mock import MockTerminal

    aid = account_id
    terminal = MockTerminal(tmp_path / "rolling.db", snapshot().model_dump())
    # Seed a broker ticket without opening the format-11 approval gate.
    plan_id = activate_pending(database, aid, terminal)["id"]
    frame, _ = roundtrip(database, aid, terminal)
    spec = PlanSpec.model_validate(rolling_spec("sell_limit"))

    def changed(*args):
        return dict(frame["payload"], price="1.10300"), {
            "execution_deadline": now_ms() + 20000, "period_end": now_ms()+60000,
            "budget": {"worst_risk":"2.00"}}

    monkeypatch.setattr(trend_pending, "target", changed)
    with database.begin() as db:
        acct = service.account(db, aid)
        plan = db.get(m.Plan, plan_id)
        spec.steps[0].rule_id = db.get(m.Revision, (plan_id, 1)).spec["steps"][0]["rule_id"]
        quote = acct.snapshot["quotes"]["EURUSD"]
        if scenario == "wide":
            quote["ask"] = "1.15"
        if scenario == "stale":
            quote["observed_at"] -= 60000
        acct.snapshot = dict(acct.snapshot, quotes={"EURUSD": dict(quote)})
        from sqlalchemy.orm.attributes import flag_modified

        flag_modified(acct, "snapshot")
        for _ in range(2):
            assert pending_entry.manage(db, acct, plan, spec, now_ms()) == "wait"
        assert entry_command(db, plan_id, 1, "entry").id == frame["command_id"]
        if scenario == "fill":
            filled = dict(acct.snapshot["orders"][0], status="position", order_type="sell")
            acct.snapshot = dict(acct.snapshot, orders=[filled])
            assert pending_entry.manage(db, acct, plan, spec, now_ms()) is None
            assert entry_command(db, plan_id, 1, "entry").id == frame["command_id"]
            return
        if scenario in ("retry", "unknown"):
            from alerts.trading.domain import digest
            from sqlalchemy import select

            def refuse(command):
                command.state = "rejected"
                command.generation = 1
                command.updated_at = now_ms() - 31000
                command.result = dict(
                    journal_recovered=scenario == "retry",
                    reason="MT4 error 146",
                    intent_hash=digest(command.payload),
                )
                db.flush()

            state = db.get(m.ConditionState, (plan_id, 1, "entry"))
            cancel_id = state.evidence["stop_cancel"]
            refuse(db.get(m.Command, cancel_id))
            assert pending_entry.manage(db, acct, plan, spec, now_ms()) == "wait"
            if scenario == "unknown":
                assert state.evidence["reason"] == "CANCEL_UNVERIFIED"
                assert state.evidence["stop_cancel"] == cancel_id
                return
            retry = db.get(m.Command, state.evidence["stop_cancel"])
            assert retry.id != cancel_id and retry.payload["action"] == "cancel"
            refuse(retry)
            for _ in range(3):
                assert pending_entry.manage(db, acct, plan, spec, now_ms()) == "wait"
            assert state.evidence["reason"] == "CANCEL_RETRY_EXHAUSTED"
            assert len(list(db.scalars(select(m.Command)))) == 3
            return
    cancel, receipt = roundtrip(database, aid, terminal)
    assert cancel["payload"]["action"] == "cancel"
    assert receipt["state"] == "succeeded"
    with database.begin() as db:
        acct = service.account(db, aid)
        plan = db.get(m.Plan, plan_id)
        spec.steps[0].rule_id = db.get(m.Revision, (plan_id, 1)).spec["steps"][0]["rule_id"]
        stamp = db.get(m.Command, cancel["command_id"]).updated_at + 1
        stamp = max(stamp, now_ms())
        quote = dict(acct.snapshot["quotes"]["EURUSD"], observed_at=stamp)
        acct.snapshot = dict(
            acct.snapshot,
            captured_at=stamp,
            reconcile_next_snapshot=False,
            quotes={"EURUSD": quote},
        )
        monkeypatch.setattr("alerts.trading.entry_session.require_pending", lambda *_: None)
        if scenario in {"gap","late_gap"}:
            from types import SimpleNamespace
            state = db.get(m.ConditionState, (plan_id, 1, "entry"))
            if scenario == "gap":
                state.evidence = dict(state.evidence, reason="TREND_COVERAGE_UNKNOWN")
            else:
                def interrupted(*args):
                    from alerts.capabilities.context import CapabilityError
                    raise CapabilityError("TREND_COVERAGE_UNKNOWN","等待补查")
                monkeypatch.setattr(trend_pending,"target",interrupted)
            prep = SimpleNamespace(value={"invalidation":{"terminal":"TREND_COVERAGE_UNKNOWN"}})
            for terminal, expected in [("TREND_COVERAGE_UNKNOWN","paused_entries"),
                                       ("TREND_INVALIDATED","expired")]:
                prep.value["invalidation"]["terminal"] = terminal
                assert pending_entry.manage(db, acct, plan, spec, stamp, preparation=prep) == "stop"
                assert plan.state == expected
                assert entry_command(db, plan_id, 1, "entry").id == frame["command_id"]
            return
        assert pending_entry.manage(db, acct, plan, spec, stamp) == "wait"
        new = entry_command(db, plan_id, 1, "entry")
        from types import SimpleNamespace

        from alerts.trading.order_target import logical_entry

        rev = SimpleNamespace(spec=spec.model_dump())
        clone = m.Command(**{c.name: getattr(new, c.name) for c in m.Command.__table__.columns})
        assert logical_entry(db, rev, clone)
        assert not logical_entry(db, rev, db.get(m.Command, frame["command_id"]))
        assert new.id != frame["command_id"]
        assert new.payload["price"] == "1.10300"
        assert new.payload["tp"] == frame["payload"]["tp"]


@pytest.mark.parametrize("age", [29000, 30000, 31000])
def test_confirmation_grace_uses_bar_boundary(monkeypatch, age):
    from types import SimpleNamespace

    from alerts.trading import candle_pending, domain

    spec = PlanSpec.model_validate(rolling_spec("sell_limit"))
    order = dict(ticket="a", lots="0.02", sl="1.104", open_price="1.102", tp="1.098")
    opening = SimpleNamespace(id="cmd", result=dict(order=order), payload={})
    acct = SimpleNamespace(snapshot=dict(quotes={}, orders=[order]))
    events = []
    monkeypatch.setattr(candle_pending, "check_pending_side", lambda *_: None)
    monkeypatch.setattr(
        candle_pending, "target", lambda *_: domain.fail("ANALYSIS_INPUT_PENDING", "等待确认")
    )
    history = []
    monkeypatch.setattr(candle_pending,"event", lambda *a,**kw: history.append(a[2]))
    monkeypatch.setattr(candle_pending, "_state", lambda *args: events.append(args[-1]))
    monkeypatch.setattr(candle_pending, "_enqueue", lambda *a, **kw: SimpleNamespace(id="cancel"))
    monkeypatch.setattr(candle_pending, "_action_for_ticket", lambda *_: {})
    monkeypatch.setattr("alerts.trading.candle_capture.capture_period", lambda *_: (100000, 200000))
    assert candle_pending.maintain(
        SimpleNamespace(get=lambda *_: None),
        acct,
        SimpleNamespace(id="plan", approved_version=1),
        spec,
        spec.steps[0],
        opening,
        order,
        100000 + age,
    )
    assert bool(events[-1].get("stop_cancel")) == (age >= 30000)
    assert history == (["rolling_cancel"] if age >= 30000 else [])


def test_current_generation_and_environment(database, account_id):
    from alerts.capabilities.context import CapabilityError
    from alerts.trading import pending_capabilities as caps
    from alerts.trading import service

    with database.begin() as db:
        acct = service.account(db, account_id)
        at = acct.observed_at
        demo = caps.report(acct, at)
        assert demo["current"]
        acct.identity = dict(acct.identity, environment="live")
        assert caps.report(acct, at) == demo
        acct.sequence = 0
        assert not caps.report(acct, at)["current"]
        with pytest.raises(CapabilityError, match="完整账户"):
            caps.require_current(acct, "sell_stop", at)
        acct.sequence = 1
        acct.snapshot = dict(acct.snapshot, pending_expiry_v1=True, split_pending_expiry_v1=False)
        assert not caps.report(acct, at)["missing"]["sell_stop"]
        assert "split_pending_expiry_v1" in caps.report(acct, at)["missing"]["buy_stop"]


@pytest.mark.parametrize(
    "expire", [False, True, "modify", "missed", "manual", "rollback", "rollback_fill", "same"]
)
def test_rolling_supervision(database, account_id, monkeypatch, tmp_path, expire):
    from alerts import runtime_health

    # Simulate the upgraded worker only inside the isolated fixture.
    from alerts.config import settings
    from alerts.storage import Preference
    from alerts.trading import management, service, trend_pending, workflow_actions
    from alerts.trading import models as m
    from sqlalchemy import select
    from test_trading_commands import snapshot
    from test_trading_entry_modes import prepare_deferred, roundtrip, start_deferred

    from adapters.mt4.agent.mock import MockTerminal

    assert workflow_actions.WORKFLOW_FORMAT == 11
    monkeypatch.setattr(settings, "oms_trend_pending_accounts", frozenset({account_id}))
    monkeypatch.setattr(entry_signal, "bind", lambda *a, **kw: None)
    monkeypatch.setattr(managed_exit, "verify_plan_trends", lambda *a, **kw: None)
    monkeypatch.setattr(entry_signal, "verify_source", lambda *a: {"bid": "1.10000"})
    line = {"price": "1.10200"}
    monkeypatch.setattr(trend_pending, "projection", lambda *args: line.copy())
    snap = snapshot().model_dump()
    snap["trend_guard_v1"] = True
    snap["pending_modify_expiry_v1"] = expire in ("modify", "missed")
    snap["agent_build"] = "rolling-2"
    terminal = MockTerminal(tmp_path / "supervision.db", snap)
    with database.begin() as db:
        heartbeat = db.get(Preference, runtime_health.key("trading_management"))
        heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 11}}
        acct = service.account(db, account_id)
        acct.snapshot = dict(acct.snapshot, gateway_workflow=11)
        approved = prepare_deferred(
            db, acct, rolling_spec("sell_limit", missed="end" if expire == "missed" else "wait")
        )
        assert not db.scalar(select(m.Command))
        start_deferred(db, acct, approved)
        management.tick(db, acct)
        management.tick(db, acct)
        assert len(list(db.scalars(select(m.Command)))) == 1
        if expire:
            from alerts.trading import bridge

            prior = db.scalar(select(m.Command))
            prior.expires_at = 1
            assert bridge.dispatch(db, acct, 1) is None
            line["price"] = "1.10210"
            management.tick(db, acct)
            assert prior.generation is None and prior.state == "expired"
    frame, _ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["price"] == line["price"]
    if expire in ("manual", "rollback", "rollback_fill", "same"):
        from alerts.trading import bridge, schemas

        if expire.startswith("rollback"):
            monkeypatch.setattr(settings, "oms_trend_pending_accounts", frozenset())
        with database.begin() as db:
            acct = service.account(db, account_id)
            snap = dict(terminal.snapshot(), sequence=acct.sequence + 1)
            if expire == "manual":
                snap["orders"][0]["open_price"] = "1.10500"
            if expire == "rollback_fill":
                snap["orders"][0].update(status="position", order_type="sell")
            bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(snap))
            for _ in range(3):
                management.tick(db, acct)
            commands = [c for c in db.scalars(select(m.Command)) if c.state != "expired"]
            actions = sorted(c.payload["action"] for c in commands)
            if expire == "rollback_fill":
                assert actions == ["modify", "open"]
                assert len(list(db.scalars(select(m.Position)))) == 1
            elif expire == "rollback":
                assert actions == ["cancel", "open"]
            else:
                assert actions == ["open"]
                plan = db.get(m.Plan, approved["id"])
                assert plan.state == ("stopped" if expire == "manual" else "active")
        if expire == "rollback":
            cancel, _ = roundtrip(database, account_id, terminal)
            assert cancel["payload"]["action"] == "cancel"
            with database.begin() as db:
                acct = service.account(db, account_id)
                snap = dict(terminal.snapshot(), sequence=acct.sequence + 1)
                bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(snap))
                management.tick(db, acct)
                assert bridge.dispatch(db, acct, 1) is None
                assert not snap["orders"]
        return
    line["price"] = "1.10300"
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
    if expire == "missed":
        from alerts.trading import bridge

        line["price"] = "1.09900"
        with database.begin() as db:
            acct = service.account(db, account_id)
            assert bridge.dispatch(db, acct, 1) is None
            line["price"] = "1.10300"
            management.tick(db, acct)
        cancel, _ = roundtrip(database, account_id, terminal)
        assert cancel["payload"]["action"] == "cancel"
        with database.begin() as db:
            from alerts.trading import schemas

            acct = service.account(db, account_id)
            snap = dict(terminal.snapshot(), sequence=acct.sequence + 1)
            bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(snap))
            management.tick(db, acct)
            assert db.get(m.Plan, approved["id"]).state == "expired"
        return
    cancel, _ = roundtrip(database, account_id, terminal)
    if expire == "modify":
        assert cancel["payload"]["action"] == "modify"
        assert cancel["payload"]["ticket"] == frame["command_id"]
        assert terminal.snapshot()["orders"][0]["open_price"] == line["price"]
        from adapters.mt4.agent.files import FileTerminal, PreconditionChanged

        snap = terminal.snapshot()
        order = snap["orders"][0]
        order["open_price"] = frame["payload"]["price"]
        agent = FileTerminal(tmp_path, snap["identity"])
        monkeypatch.setattr(agent, "snapshot", lambda: snap)
        expiry = order["expiration"]
        order["expiration"] = expiry + 60000
        with pytest.raises(PreconditionChanged):
            agent.execute(cancel)
        assert not (tmp_path / "command.tsv").exists()
        order["expiration"] = expiry
        snap["pending_modify_expiry_v1"] = False
        with pytest.raises(PreconditionChanged):
            agent.execute(cancel)
        snap["pending_modify_expiry_v1"] = True
        agent.execute(cancel)
        fields = (tmp_path / "command.tsv").read_text().strip().split("\t")
        assert len(fields) == 30 and int(fields[29]) == expiry
        with database.begin() as db:
            acct = service.account(db, account_id)
            management.tick(db, acct)
            assert not any(c.state == "accepted" for c in db.scalars(select(m.Command)))
        return
    assert cancel["payload"]["action"] == "cancel"
    from alerts.trading import bridge, schemas

    with database.begin() as db:
        acct = service.account(db, account_id)
        snap = dict(terminal.snapshot(), sequence=acct.sequence + 1)
        bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(snap))
        management.tick(db, acct)
        management.tick(db, acct)
    replacement, _ = roundtrip(database, account_id, terminal)
    assert replacement["command_id"] != frame["command_id"]
    assert replacement["payload"]["price"] == line["price"]
    assert len(terminal.snapshot()["orders"]) == 1
    with database.begin() as db:
        acct = service.account(db, account_id)
        snap = dict(terminal.snapshot(), sequence=acct.sequence + 1)
        snap["orders"][0].update(status="position", order_type="sell")
        bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(snap))
        management.tick(db, acct)
        management.tick(db, acct)
        assert len(list(db.scalars(select(m.Position)))) == 1
        commands = [c for c in db.scalars(select(m.Command)) if c.state != "expired"]
        assert sorted(c.payload["action"] for c in commands) == ["cancel", "modify", "open", "open"]
        guard = next(c for c in commands if c.step_id == "guard")
        assert guard.payload["ticket"] == replacement["command_id"]


@pytest.mark.parametrize(
    "scenario",
    [
        "valid",
        "gap",
        "peak",
        "stale",
        "window",
        "boundary",
        "generation",
        "returned",
        "first",
        "unsupported",
        "epoch",
    ],
)
def test_stop_chase_evidence(scenario):
    from types import SimpleNamespace

    from alerts.capabilities.context import CapabilityError
    from alerts.trading.trend_chase import observe

    step = PlanSpec.model_validate(
        rolling_spec("sell_stop", missed="chase", max_chase_r="0.2", window_minutes=5)
    ).steps[0]
    prep = SimpleNamespace(value={"started_at": 1})
    acct = SimpleNamespace(generation=1)
    ticks = []

    def sample(stamp, bid, passed):
        ask = str(Decimal(bid) + Decimal("0.00010"))
        ticks.append([stamp, bid, ask])
        tape = dict(
            ticks=ticks,
            tradable=[True] * len(ticks),
            epoch="y" if passed and scenario == "epoch" else "x",
            since=1,
            sequence=len(ticks),
            bounded_market=scenario != "unsupported",
        )
        if scenario == "gap" and passed:
            tape["sequence"] += 1
        acct.snapshot = dict(
            trend_guard_v1=True,
            opening_agent_v2=True,
            opening_tapes={"EURUSD": tape},
            quotes={"EURUSD": dict(bid=bid, ask=ask)},
            captured_at=stamp,
        )
        payload = dict(
            step.intent.model_dump(),
            price="1.10000",
            sl="1.10100",
            pending_until=500000,
            max_deviation="0.00020",
        )
        result = observe(acct, prep, step, payload, Decimal("0.00001"), stamp, 1, passed)
        return payload, result

    if scenario != "first":
        sample(1000, "1.10001", False)
    if scenario == "returned":
        ticks.extend([[1300, "1.09990", "1.10000"], [1500, "1.10001", "1.10011"]])
    if scenario == "valid":
        payload, result = sample(2000, "1.09990", True)
        assert payload["order_type"] == "sell" and "pending_until" not in payload
        assert Decimal(payload["max_deviation"]) == Decimal("0.00010")
        assert Decimal(result["guard"]["limit"]) == Decimal("1.09980")
        return
    if scenario == "generation":
        acct.generation += 1
    if scenario == "peak":
        ticks.append([1500, "1.09979", "1.09989"])
    if scenario == "window":
        for stamp in range(2000, 302000, 10000):
            ticks.append([stamp, "1.09990", "1.10000"])
    with pytest.raises(CapabilityError) as error:
        sample(
            {"window": 302000, "stale": 20000}.get(scenario, 2000),
            "1.09980" if scenario == "boundary" else "1.09990",
            True,
        )
    assert error.value.code in {"TREND_MISSED", "ENTRY_LEVEL_PASSED"}


def test_independent_invalidation(monkeypatch):
    from alerts.trading.trend_pending import invalidated

    def step(**kwargs):
        return PlanSpec.model_validate(
            rolling_spec(invalidation=dict(price="1.10", direction="above", **kwargs))
        ).steps[0]

    comparison = {"observed_at": 110, "source_bid": "1.10"}
    assert invalidated(None, step(confirmation="touch"), 100, comparison, 120)
    bars = [dict(start=0, end=110, close="1.10", complete=True, source_confirmed=True)]
    monkeypatch.setattr(managed_exit, "candles_covering", lambda *_: bars)
    monkeypatch.setattr(
        managed_exit,
        "scheduled_bars",
        lambda db, bound, *_: [(0, 110)] if bound.timeframe == "D1" else [],
    )
    assert invalidated(None, step(confirmation="close", timeframe="D1"), 100, comparison, 120)


def test_rolling_gate_and_rollback(database, account_id, monkeypatch):
    from alerts.config import settings
    from alerts.storage import Preference
    from alerts.trading import pending_capabilities as caps
    from alerts.trading import service, workflow_actions

    with database.begin() as db:
        acct = service.account(db, account_id)
        assert not caps.admission(acct)
        monkeypatch.setattr(settings, "oms_trend_pending_accounts", frozenset({account_id}))
        assert not caps.admission(acct)
        acct.snapshot = dict(acct.snapshot, gateway_workflow=11)
        assert caps.admission(acct)
        acct.sequence = 0
        assert not caps.admission(acct)
        marker = db.get(Preference, workflow_actions.MINIMUM_FORMAT_KEY)
        marker.value = {"minimum": 11}
        with monkeypatch.context() as old:
            old.setattr(workflow_actions, "WORKFLOW_FORMAT", 10)
            with pytest.raises(RuntimeError, match="Unsupported OMS"):
                workflow_actions.check_execution_format(db)
        workflow_actions.check_execution_format(db)
        assert marker.value == {"minimum": 11}


def test_rolling_preview_fixed(database, account_id, monkeypatch):
    from alerts.trading import candle_stop, schemas, service

    signal = rolling_spec("sell_limit")["steps"][0]["condition"]["signal"]
    request = schemas.StopPreview(
        account_id=account_id,
        symbol="EURUSD",
        revision_id="rev",
        side="sell",
        fixed_sl="1.10400",
        rolling=signal,
        sizing=dict(
            price="1.00000",
            lots="0.02",
            max_loss_usd="10",
            max_account_risk_usd="50",
            max_deviation="0.00020",
            market=False,
            dynamic=True,
            rule_version="v1",
        ),
    )
    source = schemas.MarketBinding(
        composite_id="test",
        revision_id="rev",
        calendar="ny17",
        mapping_id="M",
        history_version_id="H",
    )
    monkeypatch.setattr(candle_stop, "binding", lambda *_: source)
    monkeypatch.setattr(managed_exit, "candles_covering", lambda *_: [])
    monkeypatch.setattr(entry_signal, "rolling_target", lambda *_: {"price": "1.10200"})
    with database.begin() as db:
        result = candle_stop.preview_stop(db, service.account(db, account_id), request)
        assert result["trend"]["price"] == "1.10200"
        assert Decimal(result["budget"]["worst_risk"]) == 4
        assert request.sizing.price == "1.00000"


def test_touch_gap_is_sticky(monkeypatch):
    from types import SimpleNamespace

    from alerts import composite_quotes
    from alerts.trading import trend_pending

    step = PlanSpec.model_validate(
        rolling_spec(invalidation=dict(price="1.12", direction="above", confirmation="touch"))
    ).steps[0]
    prep = SimpleNamespace(value={"started_at": 10})
    revision = SimpleNamespace(mapping_id=None, history_version_id=None)
    db = SimpleNamespace(get=lambda *_: revision)
    live = dict(
        confirmed_tail_ready=True, connection_epoch=1, live_revision=1, observed_at=11, value="1.10"
    )
    monkeypatch.setattr(inputs, "observation", lambda *_: (live, True))
    monkeypatch.setattr(composite_quotes, "sampled_observation", lambda sample: sample)
    trend_pending.watch_invalidation(db, prep, step, 11)
    live.update(live_revision=3, observed_at=13)
    trend_pending.watch_invalidation(db, prep, step, 13)
    assert prep.value["invalidation"]["terminal"] == "TREND_COVERAGE_UNKNOWN"
    live.update(live_revision=4, observed_at=14)
    trend_pending.watch_invalidation(db, prep, step, 14)
    assert prep.value["invalidation"]["terminal"] == "TREND_COVERAGE_UNKNOWN"


def test_http_legacy_cannot_remove_rolling(trading_client, monkeypatch):
    client, aid = trading_client
    client.cookies.set("session", "browser")
    headers = {
        "X-CSRF-Token": "csrf",
        **{
            "X-OMS-" + name: value
            for name, value in (
                ("Entry", "2"),
                ("Exit", "2"),
                ("Entry-Editor", "1"),
                ("Opening", "3"),
                ("Workflow", "1"),
                ("Scale", "1"),
                ("Candle-Stop", "1"),
                ("Capture-Offset", "1"),
            )
        },
    }
    query = dict(
        account_id=aid,
        expected_version=0,
        spec=rolling_spec("sell_limit"),
        idempotency_key="legacy",
    )
    path = "/api/trading/plans"
    result = client.post(path, json=query, headers=headers)
    assert result.status_code == 409 and result.json()["detail"]["code"] == "CLIENT_UPDATE_REQUIRED"
    monkeypatch.setattr(entry_signal, "bind", lambda *a, **kw: None)
    result = client.post(
        path,
        json=dict(query, idempotency_key="modern"),
        headers={**headers, "X-OMS-Trend-Pending": "1"},
    )
    assert result.status_code == 200, result.text
    legacy = dict(
        query,
        expected_version=1,
        plan_id=result.json()["id"],
        spec=pending_spec(),
        idempotency_key="remove",
    )
    result = client.post(path, json=legacy, headers=headers)
    assert result.status_code == 409 and result.json()["detail"]["code"] == "CLIENT_UPDATE_REQUIRED"


def test_rolling_workers_serialize(pg, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from alerts import runtime_health
    from alerts.config import settings
    from alerts.storage import Base, Preference
    from alerts.trading import bridge, management, service, trend_pending
    from alerts.trading import models as m
    from conftest import trading_heartbeats
    from sqlalchemy import select
    from test_trading_commands import snapshot
    from test_trading_entry_modes import prepare_deferred, start_deferred

    engine, factory = pg
    Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    monkeypatch.setattr(entry_signal, "bind", lambda *a, **kw: None)
    monkeypatch.setattr(managed_exit, "verify_plan_trends", lambda *a, **kw: None)
    monkeypatch.setattr(entry_signal, "verify_source", lambda *a: {"bid": "1.10000"})
    monkeypatch.setattr(trend_pending, "projection", lambda *_: {"price": "1.10200"})
    with factory.begin() as db:
        snap = snapshot()
        db.merge(Preference(key="oms.minimum_workflow_format", value={"minimum": 1}))
        heartbeat = db.get(Preference, runtime_health.key("trading_management"))
        heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 11}}
        acct = m.Account(
            identity=snap.identity.model_dump(),
            token_hash=bridge.digest_token("fixture"),
            enabled=True,
            snapshot=dict(snap.model_dump(), gateway_workflow=11),
            observed_at=snap.captured_at,
            generation=1,
            sequence=1,
        )
        db.add(acct)
        db.flush()
        aid = acct.id
        monkeypatch.setattr(settings, "oms_trend_pending_accounts", frozenset({aid}))
        approved = prepare_deferred(db, acct, rolling_spec("sell_limit"))
        start_deferred(db, acct, approved)
    barrier = Barrier(2, timeout=15)

    def worker(_):
        barrier.wait()
        with factory.begin() as db:
            acct = service.account(db, aid)
            management.tick(db, acct)
            return bridge.dispatch(db, acct, 1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        frames = [f for f in pool.map(worker, range(2)) if f]
    assert len(frames) == 1
    with factory.begin() as db:
        acct = service.account(db, aid)
        management.tick(db, acct)
        assert bridge.dispatch(db, acct, 1) is None
        assert len(list(db.scalars(select(m.Command)))) == 1


@pytest.mark.parametrize("second, expected", [("1.07000", "1.07000"), ("1.07001", "1.07002")])
def test_closed_period_projection_and_binding(monkeypatch, second, expected):
    from alerts.capabilities.context import CapabilityError

    body = rolling_spec("buy_stop")
    signal = body["steps"][0]["condition"]["signal"]
    signal.pop("multiplier")
    signal["points"][1].update(price=second)
    source = PlanSpec.model_validate(body).steps[0].condition.signal
    bars = [
        dict(start=i, end=i + 1, high=second, complete=True, source_confirmed=True)
        for i in (1, 2, 5)
    ]
    monkeypatch.setattr(managed_exit, "check_latest_period", lambda *_: None)
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *_: iter(()))

    def project():
        return entry_signal.rolling_target(None, source, bars, 6, {"tick_size": "0.00001"})

    assert Decimal(project()["price"]) == Decimal(expected)
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *_: iter([(3, 4)]))
    with pytest.raises(CapabilityError, match="缺少交易柱"):
        project()
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *_: iter(()))
    source.points[1].field = "high"
    bars[-1]["high"] = "1.09"
    with pytest.raises(CapabilityError, match="锚点价格"):
        project()


def test_refusal_recovery(database, account_id, monkeypatch):
    from alerts.trading import candle_pending, entry_session, service

    step = PlanSpec.model_validate(rolling_spec()).steps[0]
    with database.begin() as db:
        acct = service.account(db, account_id)
        snap = acct.snapshot
        rule = next(r for r in snap["instruments"] if r["symbol"] == "EURUSD")
        q = snap["quotes"]["EURUSD"]
        at = acct.observed_at
        live = dict(order_type="sell_stop", open_price=q["bid"])
        monkeypatch.setattr(entry_session, "closed", lambda *_: False)

        def ready(code):
            return candle_pending.cancel_ready(db, acct, step, live, f"MT4 error {code}", at)

        assert not ready(145)
        live["open_price"] = "1.00000"
        assert ready(145)
        snap["broker_halts"] = {"EURUSD": {}}
        assert not ready(132)
        snap["broker_halts"] = {}
        rule["trade_allowed"] = False
        assert not ready(133)
        rule["trade_allowed"] = True
        assert ready(133)
        monkeypatch.setattr(entry_session, "closed", lambda *_: True)
        assert not ready(132)


@pytest.mark.parametrize("remaining", [599, 600, 601])
def test_demo_rolling_cutoff_is_minute_aligned(remaining):
    from types import SimpleNamespace

    from alerts.capabilities.context import CapabilityError
    from alerts.trading import trend_pending

    acct = SimpleNamespace(identity=dict(environment="demo", broker="Dukascopy Bank SA"))
    spec = SimpleNamespace(entry_deadline=1259999)
    at = 1200000 - remaining * 1000
    if remaining <= 600:
        with pytest.raises(CapabilityError) as exc:
            trend_pending.check_open_window(acct, spec, at)
        assert exc.value.code == "TREND_WINDOW_SHORT"
    else:
        assert trend_pending.check_open_window(acct, spec, at) == at + 1000
    acct.identity["environment"] = "live"
    assert trend_pending.check_open_window(acct, spec, at) is None
    acct.identity = dict(environment="demo", broker="Other")
    assert trend_pending.check_open_window(acct, spec, at) is None


@pytest.mark.parametrize("phase", ["approve", "start", "queue", "modify", "replace"])
def test_demo_minimum_expiry(database, account_id, monkeypatch, tmp_path, phase):
    from alerts import runtime_health
    from alerts.capabilities.context import CapabilityError
    from alerts.config import settings
    from alerts.storage import Preference, now_ms
    from alerts.trading import bridge, management, schemas, service, trend_pending
    from alerts.trading import models as m
    from sqlalchemy import select
    from test_trading_commands import snapshot
    from test_trading_entry_modes import prepare_deferred, roundtrip, start_deferred

    from adapters.mt4.agent.mock import MockTerminal

    monkeypatch.setattr(settings, "oms_trend_pending_accounts", frozenset({account_id}))
    monkeypatch.setattr(entry_signal, "bind", lambda *a, **kw: None)
    monkeypatch.setattr(managed_exit, "verify_plan_trends", lambda *a, **kw: None)
    monkeypatch.setattr(entry_signal, "verify_source", lambda *a: {"bid": "1.10000"})
    line = {"price": "1.10200"}
    monkeypatch.setattr(trend_pending, "projection", lambda *a: line.copy())
    snap = snapshot().model_dump()
    snap["identity"]["broker"] = "Dukascopy Bank SA"
    snap.update(agent_build="rolling-2", pending_modify_expiry_v1=phase == "modify")
    terminal = MockTerminal(tmp_path / "expiry.db", snap)
    body = rolling_spec("sell_limit")
    cutoff = (now_ms() // 60000 + 2) * 60000
    body.update(entry_deadline=cutoff + 600000, expires_at=cutoff + 1200000)
    with database.begin() as db:
        heartbeat = db.get(Preference, runtime_health.key("trading_management"))
        heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 11}}
        acct = service.account(db, account_id)
        acct.identity = snap["identity"]
        acct.snapshot = dict(snap, gateway_workflow=11)
        if phase == "approve":
            body["entry_deadline"] = now_ms() + 600000
            with pytest.raises(CapabilityError) as exc:
                prepare_deferred(db, acct, body)
            assert exc.value.code == "TREND_WINDOW_SHORT"
            return
        approved = prepare_deferred(db, acct, body)
        if phase == "start":
            monkeypatch.setattr(entry_preparation, "now_ms", lambda: cutoff)
            with pytest.raises(CapabilityError) as exc:
                start_deferred(db, acct, approved)
            assert exc.value.code == "TREND_WINDOW_SHORT"
            return
        start_deferred(db, acct, approved)
        management.tick(db, acct)
        cmd = db.scalar(select(m.Command))
        assert cmd.expires_at <= cutoff and cmd.payload["pending_until"] == cutoff + 600000
        if phase == "queue":
            with monkeypatch.context() as late:
                late.setattr(bridge, "now_ms", lambda: cutoff)
                assert bridge.dispatch(db, acct, 1) is None
            assert cmd.generation is None and cmd.state == "expired"
            return
    frame, _ = roundtrip(database, account_id, terminal)
    original = trend_pending.check_open_window
    monkeypatch.setattr(trend_pending, "check_open_window", lambda a, s, t: original(a, s, cutoff))
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        assert len(list(db.scalars(select(m.Command)))) == 1
        line["price"] = "1.10300"
        management.tick(db, acct)
    action, _ = roundtrip(database, account_id, terminal)
    assert action["payload"]["ticket"] == frame["command_id"]
    if phase == "modify":
        assert action["payload"]["action"] == "modify"
        return
    assert action["payload"]["action"] == "cancel"
    with database.begin() as db:
        acct = service.account(db, account_id)
        bridge.sync(
            db,
            acct,
            1,
            schemas.Snapshot.model_validate(dict(terminal.snapshot(), sequence=acct.sequence + 1)),
        )
        management.tick(db, acct)
        management.tick(db, acct)
        assert bridge.dispatch(db, acct, 1) is None
        assert len(list(db.scalars(select(m.Command)))) == 2
        assert db.get(m.Plan, approved["id"]).state == "expired"
