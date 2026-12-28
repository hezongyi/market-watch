"""Scale-in contract and execution regression tests in an isolated Demo account."""

from decimal import Decimal as D

import pytest
from alerts.storage import now_ms
from alerts.trading import models as m
from alerts.trading import scale_math as calc
from alerts.trading import scale_review, service
from alerts.trading import schemas as s
from pydantic import ValidationError
from sqlalchemy import select
from test_trading_commands import account_id as demo_account
from test_trading_commands import snapshot
from test_trading_exit_followup import market as fake_market
from test_trading_handoff import handoff, prepare
from test_trading_revisions import spec

from adapters.mt4.agent.mock import MockTerminal

account_id = demo_account
market = fake_market


def policy(**patch):
    return dict(
        dict(
            version="scale_v1",
            daily="breakout",
            offset="0.3",
            spacing="0.005",
            stop_at="1.07000",
            total_lots="0.32",
            cancellation=True,
            ladder=["0.10", "0.10", "0.06", "0.04", "0.02"],
        ),
        **patch,
    )


def step(**patch):
    return dict(
        id="pyramid",
        trigger="p1",
        module="add",
        requires_break_even=True,
        condition=dict(kind="scale_v1", source="scale_v1", scale=policy(**patch)),
        intent=dict(
            action="open",
            symbol="EURUSD",
            rule_version="v1",
            entry_policy="scale_v1",
            order_type="sell",
            max_spread="0.00030",
            max_deviation="0.00020",
            max_loss_usd="100",
        ),
    )


def rules(pos, **patch):
    return dict(
        spec(),
        schema_version=2,
        positions={"p1": pos.id},
        steps=[step(**patch)],
        expires_at=now_ms() + 20 * 86400000,
        add_deadline=now_ms() + 18 * 86400000,
        max_adds=5,
        group_budget_usd="180",
    )


@pytest.mark.parametrize(
    "patch",
    [
        dict(spacing=None),
        dict(stop_at="0"),
        dict(fraction="1.2"),
        dict(cancellation=False),
        dict(total_lots="-10"),
        dict(ladder=[]),
        dict(offset="-0.1"),
    ],
)
def test_bad_policy(patch):
    with pytest.raises(ValidationError):
        s.Step.model_validate(step(**patch))


def test_no_direct_formula_or_uplift():
    raw = step()
    with pytest.raises(ValidationError):
        s.Action.model_validate(raw["intent"])
    raw["intent"]["lots"] = "1"
    with pytest.raises(ValidationError):
        s.Step.model_validate(raw)


def test_ledger_and_risk():
    proposal = s.ScalePolicy(
        **policy(
            once={"distance": "1", "ratio": "0.5"}, repeat="H4", total_lots="0.37", stop_at="1.075"
        )
    )
    rule = snapshot().instruments[0].model_dump()
    cap = calc.allocation(proposal, rule, D(".10"), 6, -1, D("1.10"))
    assert cap["spaces"] == 4 and cap["reachable"] == "0.31"
    assert cap["paths"][0]["lots"] == "0.3"
    assert calc.allocation(proposal, rule, D(".05"), 6, -1, D("1.10"))["once"] == "0.02"
    args = (
        [dict(open_price="1.10000", sl="1.09800", lots="0.2")],
        -1,
        D("100000"),
        D("1.09440"),
        D("1.09450"),
    )
    new = [dict(price="1.09440", sl="1.09960", lots="0.10")]
    for pips, expected in [(30, "19"), (40, "-1"), (51, "-12")]:
        row = calc.simulate(*args, D(".0001") * pips, new, D(80))["rows"][0]
        assert row["before"]["floating"] == "110" and row["after"]["floating"] == "109"
        assert row["after"]["after"] == expected and row["after"]["risk"] == "52"
        assert row["remaining"] == "28" and row["after"]["stopped"] == "-12"


def bar(start=0):
    return dict(
        start=start,
        end=start + 60000,
        open="1.098",
        close="1.095",
        high="1.099",
        low="1.095",
        complete=True,
        source_confirmed=True,
    )


@pytest.mark.parametrize("d", [1, -1])
def test_edges(d):
    last = D("1.10000")
    stop = last + d * D(".006")
    for diff, reason in [("0.005", "SCALE_GAP"), ("0.0051", None), ("0.0059", "SCALE_LIMIT")]:
        assert calc.boundary(d, last + d * D(diff), last, D(".005"), stop, D(".0001")) == reason
    tick = D(".00001")
    for mode, expected in [("breakout", "1.0996" if d > 0 else "1.0944"), ("limit", "1.0965")]:
        target = calc.levels(bar(), ".002", d, mode, tick)
        assert target["price"] == expected and target["sl"] == ("1.0944" if d > 0 else "1.0996")


def arm(database, aid, terminal, **patch):
    _, target = handoff(database, aid, terminal)
    with database.begin() as db:
        acct = service.account(db, aid)
        pos = db.scalar(select(m.Position))
        q = prepare(db, acct, rules(pos, **patch), pid=target.plan_id, version=1)
        service.apply_plan(db, acct, q)
        return q


def test_scale_review_and_estimate(database, account_id, tmp_path, market, monkeypatch):
    terminal = MockTerminal(tmp_path / "scale.db", snapshot().model_dump())
    q = arm(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        pos = db.scalar(select(m.Position))
        monkeypatch.setattr(
            scale_review,
            "sample",
            lambda *a: dict(atr14="0.002", reference_end=60000, reference_bar=bar()),
        )
        query = s.ScaleEstimate(
            account_id=acct.id,
            ticket=pos.ticket,
            step=step(),
            distance="0.003",
            max_account_risk_usd="400",
            group_budget_usd="180",
            max_adds=5,
        )
        result = scale_review.estimate(db, acct, query)
        assert result["rows"][0]["price"] == "1.0944" and result["rows"][0]["after"]["risk"] == "52"
        assert db.get(m.TradingGroup, pos.group_id).budget["total_lots"] == "0.32"
        assert not db.scalar(select(m.Command.id).where(m.Command.plan_id == q.plan_id))
    terminal.close()


@pytest.mark.parametrize("termination", ["dynamic", "workflow_pause", "workflow_stop", "paused_reprice", "stop", "closed", "pause", "gap", "budget", "race", "partial", "partial_cancel", "partial_closed", "partial_both", "partial_protected", "partial_offline", "missing", "expired", "conflicting", "rewritten"])
def test_daily_roundtrip(database, account_id, tmp_path, market, monkeypatch, termination):
    from alerts.trading import management
    from alerts.trading import scale_engine as engine
    from test_trading_management import roundtrip
    from test_trading_revisions import quote

    terminal = MockTerminal(tmp_path / "daily.db", snapshot().model_dump())
    if termination=="dynamic":
        from alerts import runtime_health
        from alerts.storage import Preference
        from alerts.trading import candle_stop
        from test_trading_candle_initial import POLICY
        source=s.MarketBinding(composite_id="mt4-btc:test",revision_id="rev",calendar="utc0",history_version_id="rev")
        monkeypatch.setattr(candle_stop,"binding",lambda *a,**kw:source)
        monkeypatch.setattr(candle_stop,"resolve",lambda *args,**kw:dict(sl="1.09980"))
        with database.begin() as db:
            role=db.get(Preference,runtime_health.key("trading_management"))
            role.value={**role.value,"watermark":{"workflow":8}}
        q=arm(database,account_id,terminal,initial_stop_v1=POLICY)
    else:
        q = arm(database, account_id, terminal)
    day = now_ms() - 500
    monkeypatch.setattr(engine, "capture_period", lambda *a: (day, day + 86400000))
    monkeypatch.setattr(engine, "prior", lambda *a: day - 60000)
    monkeypatch.setattr(
        engine, "candle_capture_bar", lambda *a, **kw: dict(bar=bar(day - 60000), atr="0.002")
    )
    monkeypatch.setattr(engine, "market", lambda db, acct, *a: acct.snapshot["quotes"]["EURUSD"])

    def tick(ask):
        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = db.get(m.Plan, q.plan_id)
            if not engine.fact(db, plan, "pyramid"):
                db.add(
                    m.ConditionState(
                        plan_id=plan.id,
                        version=plan.approved_version,
                        step_id="pyramid",
                        evidence={"since": day - 100},
                    )
                )
                db.flush()
            quote(acct, ask)
            management.tick(db, acct)
            return engine.fact(db, plan, "pyramid").evidence

    state = tick("1.09700")
    assert state["status"] == "submitted", state
    assert tick("1.09700")["command"] == state["command"]
    if termination=="dynamic":
        frame,_=roundtrip(database,account_id,terminal)
        assert frame["payload"]["sl"]=="1.09980"
        terminal.close()
        return
    if termination.startswith("workflow_"):
        from alerts.trading import bridge, workflow_actions

        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = db.get(m.Plan, q.plan_id)
            cmd = db.get(m.Command, state["command"])
            assert cmd.state == "accepted" and cmd.generation is None
            from alerts.trading.commands import blocking
            assert blocking(db, acct.id) == cmd.id
            assert blocking(db, acct.id, include_waiting_entries=False) is None
            op = "stop_add" if termination == "workflow_stop" else "pause_add"
            workflow_actions.change(db, acct, s.WorkflowControl(
                account_id=acct.id, plan_id=plan.id, version=plan.version,
                approved_version=plan.approved_version, control=op,
                control_seq=workflow_actions.control(db, plan).sequence, idempotency_key=op,
            ))
        with database.begin() as db:
            acct = service.account(db, account_id)
            assert bridge.dispatch(db, acct, acct.generation) is None
            cmd = db.get(m.Command, state["command"])
            assert cmd.state == "rejected" and cmd.generation is None
            assert terminal.query(cmd.id) is None
            assert db.get(m.Plan, q.plan_id).state == "active"
        terminal.close()
        return
    frame, _ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["order_type"] == "sell_stop"
    assert tick("1.09700")["status"] == "pending"
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, q.plan_id)
        row = engine.fact(db, plan, "pyramid")
        if termination == "paused_reprice":
            from alerts.trading import workflow_actions

            original = db.get(m.Command, row.evidence["opening"])
            run = db.scalar(select(m.RuleRun).where(m.RuleRun.command_id == original.id))
            # A price amendment was rejected locally before the terminal ever saw it.
            amend = m.Command(account_id=acct.id, plan_id=plan.id, version=plan.approved_version,
                request_id="si_amend", step_id="si_amend", intent_hash="test",
                payload={"action":"modify", "ticket":original.result["order"]["ticket"], "price":"1.09390"},
                state="rejected", expires_at=now_ms()+60000, result={"code":"ENTRIES_PAUSED"})
            db.add(amend)
            db.flush()
            row.evidence = {**row.evidence, "command":amend.id}
            workflow_actions.change(db, acct, s.WorkflowControl(
                account_id=acct.id, plan_id=plan.id, version=plan.version, rule_id=run.rule_id,
                approved_version=plan.approved_version, control="pause_add",
                control_seq=workflow_actions.control(db, plan).sequence, idempotency_key="pause-reprice"))
    if termination == "paused_reprice":
        tick("1.09700")
        cancellation, _ = roundtrip(database, account_id, terminal)
        assert cancellation["payload"]["action"] == "cancel"
        assert cancellation["payload"]["ticket"] == original.result["order"]["ticket"]
        assert not tick("1.09700").get("command")
        with database.begin() as db:
            assert db.get(m.Plan, q.plan_id).state == "active"
        terminal.close()
        return
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, q.plan_id)
        row = engine.fact(db, plan, "pyramid")
        if termination == "stop":
            monkeypatch.setattr(scale_review, "sample", lambda *a: dict(
                atr14="0.002", reference_end=60000, reference_bar=bar()
            ))
            estimate = scale_review.estimate(db, acct, s.ScaleEstimate(
                account_id=acct.id, ticket=db.scalar(select(m.Position)).ticket,
                step=step(), distance="0.003", max_account_risk_usd="400",
                group_budget_usd="180", max_adds=5, add_deadline=now_ms()+864000000,
            ))
            assert estimate["allocation"]["available_count"] == 4
            assert estimate["allocation"]["available_lots"] == "0.22"
            assert D(estimate["pending_risk"]) == D(52)
            assert estimate["rows"][0]["after"]["risk"] == "52"
        if termination in {"race", "partial", "partial_cancel", "partial_closed", "partial_both", "partial_protected", "partial_offline", "missing", "expired", "conflicting", "rewritten"}:
            from alerts.trading import bridge

            opening = row.evidence["opening"]
            if termination == "race":
                service.control_plan(db, acct, s.ControlPlan(
                    account_id=acct.id, plan_id=plan.id, version=plan.approved_version,
                    idempotency_key="pause", control="pause_entries",
                ))
                management.tick(db, acct)
                cancel = bridge.dispatch(db, acct, 1)
                assert cancel["payload"]["action"] == "cancel"
                bridge.receipt(db, acct, 1, s.Receipt(
                    command_id=cancel["command_id"], state="rejected",
                    evidence={"reason": "pending already filled"},
                ))
            snap = terminal.snapshot()
            order = next(o for o in snap["orders"] if o["ticket"] == opening)
            if termination in {"race", "partial", "partial_cancel", "partial_closed", "partial_both", "partial_protected", "partial_offline"}:
                if termination.startswith("partial"):
                    pending_order = dict(order)
                    order["open_time"] = order["broker_time"] = "2026.12.22 11:43:31"
                    order["lots"] = "0.04"
                monkeypatch.setattr("alerts.trading.order_target.verified_fill_time",
                                    lambda *a, **kw: now_ms())
                order.update(status="position", order_type="sell")
                order.pop("expiration")
                if termination == "partial_offline":
                    snap["orders"].remove(order)
                    snap["history_truncated"] = True
                    snap["history"].extend([dict(pending_order, status="cancelled", lots="0.06"),
                                            dict(order, status="closed", close_time="2026.12.22 11:45:00",
                                                 close_price="1.09440")])
            else:
                snap["orders"].remove(order)
                if termination in {"expired", "conflicting", "rewritten"}:
                    snap["history"].append(dict(order, status="cancelled"))
                    if termination in {"conflicting", "rewritten"}:
                        snap["history"].append(dict(order, status="closed", order_type="sell"))
                        if termination == "rewritten":
                            snap["history"][-1]["comment"] = "broker close"
            for n in range(3):
                snap.update(sequence=acct.sequence + 1, captured_at=now_ms())
                bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
                if termination == "partial_offline":
                    if n == 0:
                        management.tick(db, acct)
                        assert row.evidence.get("command") and engine.unresolved_quantity(db, acct)
                        snap["history_truncated"] = False
                        continue
                    management.tick(db, acct)
                    assert not engine.unresolved_quantity(db, acct)
                    assert row.evidence["count"] == 1 and D(row.evidence["used_lots"]) == D(".04")
                    assert not row.evidence.get("reservation")
                    assert db.get(m.Position, row.evidence["last_fill"]["id"]).status == "closed"
                    continue
                if n == 0 and termination.startswith("partial"):
                    from test_trading_commands import approved

                    quote(acct, "1.10000")
                    another = service.submit_command(db, acct, approved(db, acct))
                    assert bridge.dispatch(db, acct, 1) is None
                    blocked = db.get(m.Command, another["id"])
                    assert blocked.state == "rejected" and blocked.result["code"] == "RECONCILIATION_REQUIRED"

                management.tick(db, acct)
            if termination == "partial_offline":
                terminal.close()
                return
            if termination.startswith("partial"):
                assert plan.state == "paused_entries"
                assert row.evidence["count"] == 1 and D(row.evidence["used_lots"]) == D(".04")
                assert D(row.evidence["reservation"]["lots"]) == D(".06")
                assert row.evidence["reservation"]["count"] == 0
                assert D(row.evidence["reservation"]["risk"]) == D("31.2")
                assert not row.evidence.get("pending") and not row.evidence.get("cancel")
                assert not bridge.dispatch(db, acct, 1)
                def refresh():
                    snap.update(sequence=acct.sequence + 1, captured_at=now_ms())
                    bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
                    management.tick(db, acct)
                    assert not bridge.dispatch(db, acct, 1)

                if termination == "partial_closed":
                    snap["orders"].remove(order)
                    snap["history_truncated"] = False
                    snap["history"].append(dict(order, status="closed", open_time=order.get("open_time") or order["broker_time"],
                                                close_time=order["broker_time"], close_price="1.09440"))
                    refresh()
                    assert row.evidence.get("partial")
                    snap["history"].append(dict(pending_order, status="cancelled", lots="0.06"))
                    refresh()
                    assert not row.evidence.get("command") and not row.evidence.get("reservation"), row.evidence
                    assert not engine.unresolved_quantity(db, acct)
                    terminal.close()
                    return
                if termination == "partial_both":
                    snap["history_truncated"] = False
                    order["lots"] = "0.07"
                    snap["history"].append(dict(pending_order, status="cancelled", lots="0.03"))
                    refresh()
                    assert not row.evidence.get("command") and not row.evidence.get("reservation")
                    assert row.evidence["count"] == 1 and D(row.evidence["used_lots"]) == D(".07")
                    assert not engine.unresolved_quantity(db, acct)
                    terminal.close()
                    return
                if termination == "partial_protected":
                    order["sl"] = "1.09800"
                    db.add(m.Command(account_id=acct.id, plan_id=plan.id, version=plan.approved_version,
                                     request_id="protected-child", step_id="guard-child", intent_hash="test",
                                     payload={"action":"modify", "ticket":opening, "sl":order["sl"]},
                                     state="succeeded", expires_at=now_ms()+60000, result={"order":dict(order)}))
                    db.flush()
                if termination == "partial_cancel":
                    snap["history"].append(dict(pending_order, status="cancelled", lots="0.06"))
                    snap["history_truncated"] = True
                    refresh()
                    assert row.evidence["reservation"]["count"] == 0
                    snap["history_truncated"] = False
                    refresh()
                    assert not row.evidence.get("command") and not row.evidence.get("reservation")
                    assert D(row.evidence["used_lots"]) == D(".04") and row.evidence["count"] == 1
                    assert plan.state == "paused_entries"
                    terminal.close()
                    return
                snap["history_truncated"] = False
                order.update(lots="0.07", open_price="1.09300")
                refresh()
                assert D(row.evidence["reservation"]["lots"]) == D(".06")
                order["open_price"] = pending_order["open_price"]
                for cumulative in ("0.07", "0.07", "0.10"):
                    order["lots"] = cumulative
                    snap.update(sequence=acct.sequence + 1, captured_at=now_ms())
                    bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
                    management.tick(db, acct)
                    assert row.evidence["count"] == row.evidence["index"] == 1
                    assert D(row.evidence["used_lots"]) == D(cumulative)
                    assert plan.state == "paused_entries"
                    assert not bridge.dispatch(db, acct, 1)
                assert not row.evidence.get("reservation")
                assert not row.evidence.get("command")
                assert not engine.unresolved_quantity(db, acct)
                pos = db.get(m.Position, row.evidence["last_fill"]["id"])
                assert D(engine.verified_order(db, acct, pos)["lots"]) == D(".10")
                snap["orders"].remove(order)
                snap["history"].append(dict(order, status="closed", close_time="2026.12.22 11:45:00",
                                            close_price="1.09440"))
                refresh()
                assert pos.status == "closed" and D(pos.remaining_lots) == 0
            elif termination == "race":
                assert plan.state == "paused_entries"
                assert row.evidence["last_fill"]["ticket"] == opening
                assert row.evidence["count"] == 1 and D(row.evidence["used_lots"]) == D(".10")
                assert not row.evidence.get("command")
                assert len(list(db.scalars(select(m.Position)))) == 2
            elif termination in {"missing", "conflicting", "rewritten"}:
                assert row.evidence["command"] == opening
                assert row.evidence["reservation"]["count"] == 1
            else:
                assert not row.evidence.get("command")
                assert row.evidence["count"] == 0
            terminal.close()
            return
        if termination == "closed":
            pos = db.scalar(select(m.Position))
            pos.status = "closed"
            pos.remaining_lots = "0"
            engine.owner(db, acct, pos.id).ended_at = now_ms()
        elif termination == "pause":
            service.control_plan(
                db,
                acct,
                s.ControlPlan(
                    account_id=acct.id,
                    plan_id=plan.id,
                    version=plan.approved_version,
                    idempotency_key="pause",
                    control="pause_entries",
                ),
            )
        elif termination == "gap":
            row.evidence = {**row.evidence, "observed": now_ms() - 60000}
        elif termination == "budget":
            from copy import deepcopy

            snap = deepcopy(acct.snapshot)
            extra = dict(snap["orders"][0], ticket="external", lots="1", sl="1.10360")
            snap["orders"].append(extra)
            acct.snapshot = snap
    state = tick("1.07000" if termination == "stop" else "1.09700")
    assert state["status"] == "canceling", state
    frame, _ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["action"] == "cancel"
    state = tick("1.09700")
    assert not state.get("command")
    if termination == "stop":
        assert state["status"] == "stopped"
        with database.begin() as db:
            acct = service.account(db, account_id)
            pos = db.scalar(select(m.Position))
            apply = prepare(db, acct, rules(pos), pid=q.plan_id, version=2)
            service.apply_plan(db, acct, apply)
        assert tick("1.09700")["stopped"]["reason"] == "STOP_PRICE"
    with database.begin() as db:
        assert len(list(db.scalars(select(m.Command).where(m.Command.plan_id == q.plan_id)))) == 2
    terminal.close()


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("mode", ["once", "repeat"])
def test_reversal_boundary_and_window(side, mode):
    from alerts.trading import scale_signals as sig

    raw = step(once={"distance": "1", "ratio": "0.5"}, repeat="H4")
    raw["intent"]["order_type"] = side
    if side == "buy":
        raw["condition"]["scale"]["stop_at"] = "1.13"
    rule = s.Step.model_validate(raw)

    def mirror(price):
        return price if side == "sell" else str(D("2.2") - D(price))

    state = dict(since=1)
    sig.watch_quote(
        state,
        rule,
        dict(open_price="1.1", sl=mirror("1.103")),
        dict(ask="1.097", bid="1.103", observed_at=2),
        True,
    )
    assert state["started"] == 2

    def feed(start, close):
        lo, hi = sorted([mirror("1.094"), mirror("1.097")])
        sig.candle(
            state,
            rule,
            mode,
            dict(bar(start), high=hi, low=lo, open=mirror("1.095"), close=mirror(close)),
            "0.002",
            D(".00001"),
        )

    feed(1, "1.096")
    feed(60001, "1.095")
    assert "target" not in state[mode]
    feed(120001, "1.096")
    assert D(state[mode]["target"]["price"]) == D(mirror("1.0934"))
    for close in ["1.0934", "1.0933"]:
        from copy import deepcopy

        clone = deepcopy(state)
        sig.candle(
            clone,
            rule,
            mode,
            dict(
                bar(180001),
                open=mirror("1.095"),
                high=mirror("1.11") if side == "sell" else mirror("1.09"),
                low=mirror("1.09") if side == "sell" else mirror("1.11"),
                close=mirror(close),
            ),
            "0.002",
            D(".00001"),
        )
        clone.update(day=0, day_end=1000000)
        result = sig.choose(clone, rule, 240001, 1000000)
        assert bool(result) == (close == "1.0933")
        assert bool(sig.choose(clone, rule, 420001, 1000000)) == (close == "1.0933")
        assert not sig.choose(clone, rule, 540001, 1000000)


def test_control_boundary(database, account_id, market, tmp_path):
    from alerts.trading import scale_engine as engine

    terminal = MockTerminal(tmp_path / "pause.db", snapshot().model_dump())
    q = arm(database, account_id, terminal, repeat="H4")
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, q.plan_id)
        db.add(
            m.ConditionState(
                plan_id=plan.id,
                version=plan.version,
                step_id="pyramid",
                evidence=dict(
                    status="ready",
                    candidate={"mode": "repeat"},
                    repeat={"frozen": {"at": now_ms()}},
                    since=1,
                ),
            )
        )
        db.flush()
        start = now_ms()
        for control in ("stop_management", "activate"):
            service.control_plan(
                db,
                acct,
                s.ControlPlan(
                    account_id=acct.id,
                    plan_id=plan.id,
                    version=plan.version,
                    idempotency_key=control,
                    control=control,
                ),
            )
        state = engine.fact(db, plan, "pyramid").evidence
        assert state["since"] >= start and "candidate" not in state and "repeat" not in state
    terminal.close()


@pytest.mark.parametrize("mode", ["once", "repeat", "intrabar"])
def test_close_market_execution(database, account_id, market, tmp_path, monkeypatch, mode):
    from alerts.trading import management
    from alerts.trading import scale_engine as engine
    from test_trading_management import roundtrip
    from test_trading_revisions import quote

    terminal = MockTerminal(tmp_path / "market.db", snapshot().model_dump())
    options = (
        {"repeat": "M1"}
        if mode == "repeat"
        else {
            "ladder": [],
            "spacing": None,
            "stop_at": None,
            "once": {"timeframe": "M1", "distance": "1", "ratio": "0.5"},
        }
    )
    if mode == "intrabar":
        options["once"]["confirmation"] = "intrabar"
    from test_trading_revisions import steps

    _, target = handoff(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        pos = db.scalar(select(m.Position))
        body = rules(pos, daily=None, protect=["be"], flatten=["flat"], **options)
        guard = steps()[1]
        guard.update(id="be", condition=dict(kind="at_or_above", source="mt4_r_v1", threshold="3"))
        guard.pop("after")
        guard["intent"]["position_step"] = "p1"
        close = steps()[3]
        close.pop("after")
        close.update(
            id="flat",
            retain_broker_tp=True,
            exit_window_seconds=300,
            condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.08000"),
        )
        close["intent"].pop("original_fraction")
        close["intent"].update(position_step="p1", close_remaining=True)
        body["steps"].extend([guard, close])
        q = prepare(db, acct, body, pid=target.plan_id, version=1)
        service.apply_plan(db, acct, q)
    start = now_ms() - 120500
    visible = start + 60000 if mode == "intrabar" else start + 120000
    monkeypatch.setattr(engine, "market", lambda db, acct, *a: acct.snapshot["quotes"]["EURUSD"])
    monkeypatch.setattr(engine, "prior", lambda db, b, left: left - 60000)
    monkeypatch.setattr(
        engine,
        "periods",
        lambda db, b, left, t: ((x, x + 60000) for x in range(left, min(visible, t) - 59999, 60000)),
    )

    def sample(db, b, left, at):
        close = {start - 60000: "1.095", start: "1.096", start + 60000: "1.0933"}[left]
        return dict(
            bar=dict(
                bar(left),
                open="1.095",
                high="1.097",
                low="1.094" if left == start else "1.093",
                close=close,
            ),
            atr="0.002",
        )

    monkeypatch.setattr(engine, "candle_capture_bar", sample)
    monkeypatch.setattr("alerts.trading.order_target.verified_fill_time", lambda *a, **kw: now_ms())
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, q.plan_id)
        db.add(
            m.ConditionState(
                plan_id=plan.id,
                version=plan.version,
                step_id="pyramid",
                evidence=dict(since=start, eligible=start, started=start, observed=now_ms()),
            )
        )
        db.flush()
        quote(acct, "1.09600" if mode == "intrabar" else "1.09340")
        management.tick(db, acct)
        state = engine.fact(db, plan, "pyramid").evidence
        assert state["status"] == "submitted", state
    frame, _ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["sl"] == "1.0976"
    assert D(frame["payload"]["lots"]) == D("0.1" if mode == "repeat" else "0.05")
    if mode == "intrabar":
        assert frame["payload"]["order_type"] == "sell_stop"
        opening = frame["command_id"]
        expiry = frame["payload"]["pending_until"]
        visible += 60000
        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = db.get(m.Plan, q.plan_id)
            row = engine.fact(db, plan, "pyramid")
            row.evidence = {**row.evidence, "once": {**row.evidence["once"], "next_check": 0}}
            quote(acct, "1.09600")
            management.tick(db, acct)
            assert row.evidence["opening"] == opening
            assert row.evidence["command"] != opening, row.evidence
        frame, amended = roundtrip(database, account_id, terminal)
        assert frame["payload"]["action"] == "modify"
        assert frame["payload"]["ticket"] == opening
        assert D(frame["payload"]["price"]) == D("1.0924")
        assert amended["evidence"]["order"]["expiration"] == expiry
        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = db.get(m.Plan, q.plan_id)
            row = engine.fact(db, plan, "pyramid")
            row.evidence = {**row.evidence, "observed": now_ms() - 60000}
            monkeypatch.setattr(engine, "market", lambda *a: engine.fail("QUOTE_STALE", "断流"))
            management.tick(db, acct)
            assert plan.state == "paused_entries"
            assert row.evidence["cancel"] == "COVERAGE_UNKNOWN"
        frame, _ = roundtrip(database, account_id, terminal)
        assert frame["payload"]["action"] == "cancel"
        terminal.close()
        return
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, q.plan_id)
        management.tick(db, acct)
        state = engine.fact(db, plan, "pyramid").evidence
        assert state["last_result"]["reason"] == "FILLED" and state["count"] == 1, state
        fills = [e["payload"] for e in service.plan_view(db, plan)["timeline"]
                 if e["kind"] == "scale_updated" and e["payload"].get("reason") == "FILLED"]
        assert len(fills) == 1 and fills[0]["scale_order"]["ticket"] == state["last_fill"]["ticket"]
        assert fills[0]["used_lots"] == state["used_lots"]
        assert len(list(db.scalars(select(m.Position)))) == 2
        assert plan.state == "active"
        spec = s.PlanSpec.model_validate(db.get(m.Revision, (plan.id, plan.version)).spec)
        materialized = engine.expand(db, acct, plan, spec)
        assert len(materialized.steps) == 4 and not spec.steps[2].targets
        assert len(materialized.steps[2].targets) == 2
        # A subsequent review may select only the added position for an exit.
        # A simultaneous ordinary reduction must never hide a full exit.
        scoped = materialized.model_copy(deep=True)
        parent = scoped.steps[0]
        parent.condition.scale.flatten = []
        added = scoped.steps[2].targets[-1]
        scoped.steps[2].targets = [added]
        scoped.steps[2].id = "flat_added"
        partial = scoped.steps[2].model_copy(deep=True)
        partial.id = "partial"
        partial.intent.close_remaining = False
        scoped.steps.insert(2, partial)
        for name, expected in (("partial", "REDUCTION"), ("flat_added", "FLATTEN")):
            hit = m.ConditionState(plan_id=plan.id, version=plan.version, step_id=name,
                                   evidence={"exit_signal": {"at": now_ms()}})
            db.add(hit)
            db.flush()
            assert engine.conflict(db, plan, scoped, parent) == expected
            if name == "partial":
                first_hit = hit
        db.delete(first_hit)
        db.delete(hit)
        db.flush()
        quote(acct, "1.07990")
        management.tick(db, acct)
        e = engine.fact(db, plan, "flat").evidence
        assert len(e["scale_scope"]) == 2, e
    for i in range(2):
        frame, _ = roundtrip(database, account_id, terminal)
        assert frame["payload"]["action"] == "close"
        with database.begin() as db:
            acct = service.account(db, account_id)
            quote(acct, "1.08100" if mode == "repeat" else "1.07990")
            management.tick(db, acct)
    assert not terminal.snapshot()["orders"]
    terminal.close()


def test_unbound_draft(database, account_id):
    formula = step()
    formula.pop("trigger")
    with database.begin() as db:
        acct = service.account(db, account_id)
        raw = dict(
            spec(),
            schema_version=2,
            pending_scale=formula,
            group_budget_usd="180",
            max_adds=5,
            add_deadline=now_ms() + 120000,
        )
        result = service.save_plan(
            db,
            acct,
            s.SavePlan(
                account_id=account_id, idempotency_key="pending", expected_version=0, spec=raw
            ),
        )
        assert result["spec"]["pending_scale"]["condition"]["scale"]["daily"] == "breakout"
        assert (
            "HOLDINGS_REQUIRED" in service.preview(db, acct, db.get(m.Plan, result["id"]))["issues"]
        )
        assert not db.scalar(select(m.Command.id))


def test_entry_binding(database, account_id, market, tmp_path):
    from alerts.trading import management, templates
    from test_trading_management import roundtrip
    from test_trading_revisions import steps

    terminal = MockTerminal(tmp_path / "entry.db", snapshot().model_dump())
    with database.begin() as db:
        acct = service.account(db, account_id)
        formula = step()
        formula.update(trigger="entry")
        entry = steps()[0]
        body = dict(
            spec(),
            schema_version=2,
            steps=[entry, formula],
            group_budget_usd="180",
            max_adds=5,
            add_deadline=now_ms() + 120000,
        )
        q = prepare(db, acct, body)
        template = templates.recipe(s.PlanSpec.model_validate(body), ["add"])
        assert "stop_at" not in template["steps"][0]["condition"]["scale"]
        service.apply_plan(db, acct, q.model_copy(update={"confirm_entry": True}))
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        assert db.scalar(select(m.TradingGroup)).budget["total_lots"] == "0.32"
        assert db.get(m.ConditionState, (q.plan_id, 1, "pyramid")).evidence["group"]
    terminal.close()


@pytest.mark.parametrize("side", [-1, 1])
@pytest.mark.parametrize("daily", ["limit", "breakout"])
def test_eight_days_and_daily_ownership(daily, side):
    from alerts.trading import scale_signals as sig

    raw = step(daily=daily, repeat="H4")

    def mirror(price):
        return D(price) if side < 0 else D("2.2") - D(price)

    if side > 0:
        raw["intent"]["order_type"] = "buy"
        raw["condition"]["scale"]["stop_at"] = "1.13"
    rule = s.Step.model_validate(raw)
    p = rule.condition.scale
    last = mirror("1.10")
    used = D(0)
    count = 0
    state = dict(since=0, eligible=0)
    for day, value, reason in [
        (1, "1.0965", "SCALE_GAP"),
        (2, "1.0944", None),
        (3, "1.0944", None),
        (4, "1.0894", "SCALE_GAP"),
        (5, "1.0893", None),
        (6, "1.084", None),
    ]:
        sizes = calc.allocation(
            p,
            snapshot().instruments[0].model_dump(),
            D(".1"),
            5,
            side,
            last,
            count=count,
            index=count,
            used=used,
        )
        price = mirror(value)
        assert calc.boundary(side, price, last, D(sizes["gap"]), D(p.stop_at)) == reason
        state.update(day=day * 86400000, day_end=(day + 1) * 86400000)
        state["daily"] = dict(
            day=state["day"], start=state["day"], end=state["day_end"], target={"price": str(price)}
        )
        candidate = sig.choose(state, rule, state["day"], 10**12)
        assert candidate["kind"] == ("limit" if daily == "limit" else "stop")
        if reason or day == 2:
            sig.finish(state, "daily", state["day"] + 1, reason or "EXPIRED")
            assert not sig.choose(state, rule, state["day"] + 2, 10**12)
            continue
        if day == 6:
            state.update(
                pending={"mode": "daily"},
                repeat=dict(
                    start=1, target={"price": "1"}, frozen=dict(deadline=10**12, at=state["day"])
                ),
            )
            assert sig.choose(state, rule, state["day"], 10**12)["mode"] == "daily"
            assert state["last_result"]["reason"] == "GROUP_RESERVED"
        used += D(sizes["next_lots"])
        last = mirror("1.0943") if day == 3 else price
        count += 1
        state["filled_day"] = state["day"] + (86400000 if day == 6 else 0)
        sig.finish(state, "daily", state["filled_day"], "FILLED")
    assert used == D("0.26") and count == 3
    state.pop("pending")
    state["day"] = state["filled_day"]
    state["day_end"] += 86400000
    state["daily"] = dict(
        day=state["day"], start=state["day"], end=state["day_end"], target={"price": str(last)}
    )
    assert not sig.choose(state, rule, state["day"], 10**12)
    for n, mark in enumerate([p.stop_at, str(last)]):
        sig.watch_quote(
            state, rule, {}, dict(observed_at=8 * 86400000 + n, ask=mark, bid=mark), True
        )
    assert state["stopped"]["reason"] == "STOP_PRICE"


def test_replay_and_body_orientation():
    from alerts.trading.scale_replay import walk

    for d, expected in [(1, "1.09725"), (-1, "1.09575")]:
        for opening, close in [("1.098", "1.095"), ("1.095", "1.098")]:
            r = calc.levels(
                dict(bar(), open=opening, close=close),
                ".002",
                d,
                "limit",
                D(".00001"),
                fraction=D(".25"),
            )
            assert r["price"] == expected
    p = s.ScalePolicy(**policy())
    days = [
        dict(bar=bar(), atr="0.002"),
        dict(bar=dict(bar(60000), low="1.093", high="1.100"), atr="0.002"),
    ]
    result = walk(p, -1, D(".00001"), D("1.10"), D(".005"), D(".32"), p.ladder, days)
    assert result[0]["possible_lots"] == ["0", "0.10"]


@pytest.mark.parametrize("friday", ["2026-12-11T22:00:00+00:00", "2026-07-10T21:00:00+00:00"])
def test_scale_weekend_calendar(monkeypatch, friday):
    from datetime import datetime
    from types import SimpleNamespace

    from alerts.trading import scale_calendar as calendar

    start = int(datetime.fromisoformat(friday).timestamp() * 1000)
    day = 86400000
    windows = [(start + i * day, start + (i + 1) * day) for i in range(-1, 3)]
    monkeypatch.setattr(calendar, "source_periods", lambda *a: windows)
    source = SimpleNamespace(calendar="ny17", composite_id="fx")
    assert list(calendar.periods(None, source, start - day, start + 3 * day)) == [
        windows[0], windows[3]
    ]
    source.calendar = "utc0"
    assert list(calendar.periods(None, source, start - day, start + 3 * day)) == windows


def test_first_daily_open_and_exclusive_cutoff(monkeypatch):
    from types import SimpleNamespace

    from alerts.trading import scale_calendar as calendar

    day = 86400000
    windows = [(i * day, (i + 1) * day) for i in range(6)]
    monkeypatch.setattr(calendar, "periods", lambda *a: windows)
    src = SimpleNamespace(calendar="utc0")
    assert calendar.daily_windows(None, src, day, 2 * day, 3) == [day]
    assert calendar.daily_windows(None, src, day + 1, 2 * day, 3) == []
    assert calendar.daily_windows(None, src, day + 1, 4 * day, 1) == [2 * day]


def test_rejected_once_is_not_presented_as_consumed_volume():
    from alerts.trading.scale_signals import describe

    rule = s.Step.model_validate(step(once={"distance": "1", "ratio": "0.5"}))
    state = {
        "stopped": {"reason": "ADD_LIMIT"},
        "last_result": {"mode": "once", "reason": "REJECTED", "broker_error": "3"},
    }
    assert "加仓被拒（MT4 错误 3）" in describe(rule, state)


def test_demo_expiry_minimum_never_extends_approved_window():
    from alerts.capabilities.context import CapabilityError
    from alerts.trading.scale_engine import check_pending_window

    identity = dict(broker="Dukascopy Bank SA", environment="demo")
    payload = dict(action="open", pending_until=660000)
    check_pending_window(identity, payload, 1000)
    with pytest.raises(CapabilityError) as exc:
        check_pending_window(identity, payload, 61000)
    assert exc.value.code == "PENDING_WINDOW_SHORT"
    assert payload["pending_until"] == 660000
    check_pending_window(identity, dict(action="cancel"), 61000)
    check_pending_window(identity, dict(action="open"), 61000)


@pytest.mark.parametrize("repeat, today, expected", [
    (None, True, ["0.1", "0.15"]),
    (None, False, ["0.1", "0.05"]),
    ("H4", True, ["0.2", "0.15"]),
    ("H4", False, ["0.1", "0.05"]),
])
def test_shared_daily_capacity(repeat, today, expected):
    proposal = s.ScalePolicy(**policy(once={"distance": "1", "ratio": "0.5"}, repeat=repeat))
    cap = calc.allocation(proposal, snapshot().instruments[0].model_dump(),
                          D(".10"), 6, -1, D("1.10"), days=1, today=today)
    assert [path["lots"] for path in cap["paths"]] == expected


def test_expand_portion_scope_after_first_close(database, account_id, market, tmp_path):
    from alerts.trading import management
    from test_trading_managed_exit import action, install, position, quote
    from test_trading_management import roundtrip

    def portion(targets, threshold):
        return dict(id="part" + threshold, module="exit", portions=3, trigger="p0",
                    targets=targets, exit_scope="selected_positions",
                    condition=dict(kind="at_or_above", source="mt4_r_v1", threshold=threshold),
                    intent=action("p0", action="close"))

    with database.begin() as db:
        acct = service.account(db, account_id)
        initial, old = install(
            db, acct, [position("10", "0.32"), position("11", "0.09")],
            [portion(["p0"], "1"), dict(id="guard", module="protection",
                condition=dict(kind="at_or_above", source="mt4_r_v1", threshold="5"),
                intent=action("p1", action="modify", sl_policy="entry_break_even_v1"))],
        )
        quote(acct, "1.09400")
        management.tick(db, acct)
    terminal = MockTerminal(tmp_path / "expand.db", initial)
    frame, _ = roundtrip(database, account_id, terminal)
    assert D(frame["payload"]["lots"]) == D(".10")
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        ids = {a: db.get(m.ConditionState, (old.plan_id, 1, a)).evidence["position_id"]
               for a in ("p1", "p0")}
        revised = dict(spec(), schema_version=2, positions=ids,
                       steps=[portion(["p0", "p1"], "3")])
        q = prepare(db, acct, revised, pid=old.plan_id, version=1)
        assert not db.scalar(select(m.Event).where(m.Event.kind == "portion_reset"))
        service.apply_plan(db, acct, q)
        change = db.scalar(select(m.Event).where(m.Event.kind == "portion_reset"))
        assert change and set(change.payload["members"]) == set(ids.values())
        assert len(change.payload["retired"]) == 1
        quote(acct, "1.09000")
        management.tick(db, acct)
    amounts = []
    for _ in range(2):
        frame, _ = roundtrip(database, account_id, terminal)
        amounts.append(D(frame["payload"]["lots"]))
        with database.begin() as db:
            acct = service.account(db, account_id)
            quote(acct, "1.09")
            management.tick(db, acct)
    assert sorted(amounts) == [D(".03"), D(".07")]
    terminal.close()


@pytest.mark.parametrize("expand", [False, True, "restore", "flat_original", "flat_all", "flat_race"])
def test_three_ticket_allocation(database, account_id, market, tmp_path, monkeypatch, expand):
    from alerts.trading import bridge, management
    from alerts.trading import scale_engine as engine
    from test_trading_managed_exit import action, install, position, quote
    from test_trading_management import roundtrip

    def part(n, targets, count=3):
        return dict(id="part" + str(n), module="exit", portions=count, trigger="p0",
                    targets=targets, exit_scope="selected_positions",
                    condition=dict(kind="at_or_above", source="mt4_r_v1", threshold=str(n)),
                    intent=action("p0", action="close"))

    def tick(price):
        with database.begin() as db:
            acct = service.account(db, account_id)
            quote(acct, price)
            management.tick(db, acct)

    def close_batch(n):
        total = D(0)
        for _ in range(n):
            frame, _ = roundtrip(database, account_id, terminal)
            assert frame["payload"]["action"] == "close"
            total += D(frame["payload"]["lots"])
            tick("1.09650")
        return total

    target = ["p0", "p1"]
    with database.begin() as db:
        acct = service.account(db, account_id)
        initial, old = install(db, acct, [position("10", "0.30"), position("11", "0.40")],
                               [part(n, target) for n in range(1, 6)])
    terminal = MockTerminal(tmp_path / "three.db", initial)
    tick("1.09650")
    assert close_batch(2) == D("0.23")
    with database.begin() as db:
        acct = service.account(db, account_id)
        ids = {a: db.get(m.ConditionState, (old.plan_id, 1, a)).evidence["position_id"]
               for a in target}
        first = db.get(m.Position, ids["p0"])
        revised = rules(first, ladder=["0.06", "0.04"], total_lots="0.10")
        add = revised["steps"][0]
        add.update(trigger="p0", requires_break_even=False)
        revised.update(positions=ids, steps=[add] + [part(n, target) for n in range(2, 6)])
        if expand in ("flat_original", "flat_all", "flat_race"):
            # Approve the scope before the new ticket exists.
            flat = part(2, target)
            flat.pop("portions")
            flat.update(id="flat", exit_window_seconds=300)
            flat["intent"].update(close_remaining=True)
            if expand in ("flat_all", "flat_race"):
                add["condition"]["scale"]["flatten"] = ["flat"]
            revised.update(steps=[add, flat])
        q = prepare(db, acct, revised, pid=old.plan_id, version=1)
        service.apply_plan(db, acct, q)
    day = now_ms() - 500
    monkeypatch.setattr(engine, "capture_period", lambda *a: (day, day + 86400000))
    monkeypatch.setattr(engine, "prior", lambda *a: day - 60000)
    monkeypatch.setattr(engine, "candle_capture_bar", lambda *a, **kw: dict(bar=bar(day-60000), atr="0.002"))
    monkeypatch.setattr(engine, "market", lambda db, acct, *a: acct.snapshot["quotes"]["EURUSD"])
    monkeypatch.setattr("alerts.trading.order_target.verified_fill_time", lambda *a, **kw: now_ms())
    with database.begin() as db:
        acct = service.account(db, account_id)
        db.add(m.ConditionState(plan_id=old.plan_id, version=2, step_id="pyramid",
                               evidence={"since": day - 100}))
        db.flush()
        quote(acct, "1.09650")
        management.tick(db, acct)
    opening, _ = roundtrip(database, account_id, terminal)
    assert opening["payload"]["order_type"] == "sell_stop"
    if expand == "flat_race":
        tick("1.09390")
        with database.begin() as db:
            hit = db.get(m.ConditionState, (old.plan_id, 2, "flat")).evidence
            assert set(hit["scale_scope"]) == {"p0", "p1"}, hit
    with database.begin() as db:
        from adapters.mt4.agent.journal import canonical

        acct = service.account(db, account_id)
        snap = terminal.snapshot()
        new = next(o for o in snap["orders"] if o["ticket"] == opening["command_id"])
        new.update(status="position", order_type="sell")
        new.pop("expiration")
        snap.update(sequence=acct.sequence + 1, captured_at=now_ms())
        with terminal.db:
            terminal.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        quote(acct, "1.09550")
        management.tick(db, acct)
        state = db.get(m.ConditionState, (old.plan_id, 2, "pyramid")).evidence
        assert D(state["used_lots"]) == D(".06")
        if expand in (True, "restore"):
            ids["p2"] = state["last_fill"]["id"]
            revised.update(positions=ids, steps=[add] + [part(n, list(ids), 2) for n in range(2, 6)])
            q = prepare(db, acct, revised, pid=old.plan_id, version=2)
            service.apply_plan(db, acct, q)
            assert db.get(m.ConditionState, (old.plan_id, 3, "pyramid")).evidence["index"] == 1
    if expand in ("flat_original", "flat_all", "flat_race"):
        tick("1.09650" if expand == "flat_race" else "1.09390")
        include = expand == "flat_all"
        assert close_batch(3 if include else 2) == D(".53" if include else ".47")
        remaining = terminal.snapshot()["orders"]
        if include:
            assert not remaining
        else:
            survivor, = remaining
            assert survivor["ticket"] == opening["command_id"]
            assert D(survivor["lots"]) == D(".06")
            assert D(survivor["sl"]) == D(opening["payload"]["sl"])
        terminal.close()
        return
    if expand == "restore":
        with database.begin() as db:
            acct = service.account(db, account_id)
            guard = dict(id="guard", module="protection",
                condition=dict(kind="at_or_above", source="mt4_r_v1", threshold="5"),
                intent=action("p2", action="modify", sl_policy="entry_break_even_v1"))
            revised.update(steps=[add, guard] + [part(n, target) for n in range(2, 6)])
            q = prepare(db, acct, revised, pid=old.plan_id, version=3)
            reviewed = service.preview(db, acct, db.get(m.Plan, old.plan_id))
            first = next(item for item in reviewed["steps"] if item["step_id"] == "part2")
            assert sum(D(t["lots"]) for t in first["targets"]) == D(".15")
            service.apply_plan(db, acct, q)
        tick("1.09390")
        assert close_batch(2) == D(".15")
        terminal.close()
        return
    tick("1.09390")
    assert close_batch(3 if expand else 2) == D(".26" if expand else ".23")
    tick("1.09090")
    assert close_batch(3 if expand else 2) == D(".27" if expand else ".24")
    assert [D(o["lots"]) for o in terminal.snapshot()["orders"]] == ([] if expand else [D(".06")])
    terminal.close()


def test_rollover_only_reuses_untriggered_authorized_opportunity():
    from alerts.trading import scale_signals as sig

    rule = s.Step.model_validate(step(once={"confirmation":"intrabar","distance":"1","ratio":"1"}))
    state = dict(day_end=86400000, once={"start":60000})
    request = dict(mode="once", kind="stop", opportunity=60000, deadline=86400000)
    assert sig.rollover_allowed(state, rule, request, 86400000)
    assert not sig.rollover_allowed(state, rule, request, 86399999)
    for extra in (dict(paused=True), dict(cancel="REDUCTION"), dict(stopped={"reason":"STOP_PRICE"}),
                  dict(once={"start":60000,"frozen":{"at":86399000}}), dict(day_end=86400001)):
        assert not sig.rollover_allowed({**state, **extra}, rule, request, 86400000)


@pytest.mark.parametrize("lag", [0, 1, 2, 15])
def test_native_expiry_drift_only_with_server_clock_evidence(lag):
    from alerts.trading.scale_engine import verified_expiration

    expiry = 1797931860000
    stamp = 1797930313
    snap = {"captured_at": stamp * 1000, "broker_clock": stamp + 7200 - lag}
    expected = {"expiration": expiry}
    observed = {"expiration": expiry + lag * 1000}
    assert verified_expiration(snap, observed, expected, expiry) == expiry
    assert not verified_expiration(snap, dict(expiration=expiry + lag * 1000 + 1000), expected, expiry)
    assert not verified_expiration(snap, dict(expiration=expiry + lag * 1000 + 60000), expected, expiry)
    if lag:
        assert not verified_expiration({}, observed, expected, expiry)
    assert verified_expiration(snap, observed, dict(expiration=expiry + 1000), expiry + 60000) == expiry


def test_dukascopy_full_minute_early_receipt_is_demo_only():
    from alerts.trading.bridge import minute_early
    from alerts.trading.scale_engine import verified_expiration

    demo = {"environment":"demo", "broker":"Dukascopy Bank SA"}
    order = dict(expiration=600000)
    assert minute_early(demo, 660000, 600000)
    assert verified_expiration({"identity":demo}, order, order, 660000) == 600000
    assert not minute_early({**demo,"environment":"live"}, 660000, 600000)
    assert not minute_early(demo, 660000, 599000)
    assert not minute_early(demo, 660000, 661000)


@pytest.mark.parametrize("case", ["later", "same", "earlier", "missing", "conflict", "revised", "stop"])
def test_replay_uses_pinned_minutes_for_sell_stop(monkeypatch, case):
    from types import SimpleNamespace

    from alerts import composite_series
    from alerts.trading.scale_replay import confirmed_minutes, walk

    source = SimpleNamespace(composite_id="test", revision_id="rev1")
    first = dict(bar(60000), low="1.093")
    second = dict(bar(120000), high="1.100")
    if case == "same":
        first.update(high="1.100")
    if case == "earlier":
        first.update(low="1.095", high="1.100")
        second.update(low="1.093", high="1.099")
    if case == "conflict":
        second.update(session_conflict=True)
    today = dict(bar(60000), end=180000, observed_minutes=2, low="1.093", high="1.100")
    if case == "revised":
        today.update(high="1.101")
    days = [dict(bar=bar(), atr="0.002"), dict(bar=today, atr="0.002", input_revision=33)]
    reads = []

    def read(db, composite, frame, start, end, **kwargs):
        reads.append((composite, frame, start, end, kwargs))
        return {"bars": [first] if case == "missing" else [first, second]}

    monkeypatch.setattr(composite_series, "read_window", read)
    p = s.ScalePolicy(**policy(stop_at="1.09350" if case == "stop" else "1.07"))
    row, = walk(p, -1, D(".00001"), D("1.10"), D(".005"), D(".32"), p.ladder, days,
                minutes=lambda sample: confirmed_minutes(None, source, sample, 200000))
    if case != "stop":
        assert reads == [("test", "M1", 60000, 180000, dict(revision_id="rev1", input_revision=33, now=200000))]
    if case == "later":
        assert row["reason"] == "ASSUMED_FILL_SL"
        assert row["entry_minute"] == 60000 and row["sl_confirmed_by"] == 120000
    else:
        assert row["reason"] == "ORDER_UNKNOWN" and row["possible_lots"] == ["0", "0.10"]


def test_replay_buy_stop_not_excluded_by_bid_high():
    from alerts.trading.scale_replay import walk

    p = s.ScalePolicy(**policy(stop_at="1.13"))
    days = [dict(bar=bar(), atr="0.002"), dict(bar=bar(60000), atr="0.002")]
    row, = walk(p, 1, D(".00001"), D("1.09"), D(".005"), D(".32"), p.ladder, days)
    assert D(row["target"]["price"]) > D(days[-1]["bar"]["high"])
    assert row["reason"] == "ORDER_UNKNOWN"


def test_scale_watch_uses_filled_volume_and_compact_broker_decimals():
    from alerts.trading.scale_signals import describe

    rule = s.Step.model_validate(step())
    pending = dict(lots="0.0100000000", price="1.4365900000")
    assert describe(rule, dict(pending=pending)) == "EURUSD 空 · 已挂卖出 0.01 手，等待 1.43659"
    filled = dict(count=1, used_lots="0.0100000000", stopped={"reason": "ADD_LIMIT"},
                  last_result={"reason": "FILLED"})
    assert describe(rule, filled) == "EURUSD 空 · 已加仓 1 次，共 0.01 手，已达上限"


def test_scale_watch_explains_tier_skip_and_close_direction():
    from alerts.trading.scale_signals import describe, finish

    rule = s.Step.model_validate(step())
    state = dict(day=10, index=1, last="1.10000", sizes=dict(next_lots="0.1", gap="0.005"),
                 daily=dict(day=10, target=dict(price="1.09650")))
    finish(state, "daily", 11, "SCALE_GAP")
    assert describe(rule, state) == "EURUSD 空 · 今日跳过 · 相隔 35 pip，至少需要 50 pip · 下个交易日破位 · 第 2 档 0.1 手"
    state["pending"] = dict(mode="daily", price="1.0944000000", lots="0.1000000000")
    assert describe(rule, state) == "EURUSD 空 · 第 2/5 档 · 已挂卖出 0.1 手，等待 1.0944"
    for side, comparison in (("sell", "低于"), ("buy", "高于")):
        raw = step(once={"distance": "1", "ratio": "0.5"})
        raw["intent"]["order_type"] = side
        desc = describe(s.Step.model_validate(raw), dict(started=10, once=dict(target={"price": "1.09"})))
        assert f"等 H4 收盘{comparison} 1.09 · 按首仓 50% 加仓" in desc


@pytest.mark.parametrize("touch", ["target", "stop"])
def test_quote_history_before_break_even(
    database, account_id, market, tmp_path, monkeypatch, touch
):
    from alerts.trading import management
    from alerts.trading import scale_engine as engine
    from test_trading_management import roundtrip
    from test_trading_revisions import quote, steps

    terminal = MockTerminal(tmp_path / "before-be.db", snapshot().model_dump())
    with database.begin() as db:
        acct = service.account(db, account_id)
        formula = dict(step(stop_at="1.09000"), trigger="entry")
        entry, protect = steps()[:2]
        body = dict(
            spec(),
            schema_version=2,
            steps=[entry, protect, formula],
            group_budget_usd="180",
            max_adds=5,
            add_deadline=now_ms() + 240000,
        )
        q = prepare(db, acct, body)
        service.apply_plan(db, acct, q.model_copy(update={"confirm_entry": True}))
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    day = now_ms()
    monkeypatch.setattr(engine, "capture_period", lambda *a: (day, day + 86400000))
    monkeypatch.setattr(engine, "prior", lambda *a: day - 60000)
    monkeypatch.setattr(engine, "market", lambda db, acct, *a: acct.snapshot["quotes"]["EURUSD"])
    monkeypatch.setattr(
        engine, "candle_capture_bar", lambda *a, **kw: dict(bar=bar(day - 60000), atr="0.002")
    )
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09440" if touch == "target" else "1.09000")
        management.tick(db, acct)
    frame, _ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["action"] == "modify"
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09700")
        management.tick(db, acct)
        state = db.get(m.ConditionState, (q.plan_id, 1, "pyramid")).evidence
        if touch == "target":
            assert state["last_result"]["reason"] == "ENTRY_LEVEL_PASSED", state
            assert state["closed_day"] == day and "stopped" not in state
        else:
            assert state["stopped"]["reason"] == "STOP_PRICE"
            day += 86400000
            management.tick(db, acct)
            assert (
                db.get(m.ConditionState, (q.plan_id, 1, "pyramid")).evidence["stopped"]
                == state["stopped"]
            )
        assert len(list(db.scalars(select(m.Command)))) == 2
    terminal.close()


def test_scale_gap_units():
    from alerts.trading.scale_signals import daily_skip

    result = dict(reason="SCALE_GAP", last="150", gap="0.5", target=dict(price="149.75"))
    assert daily_skip("USDJPY.m", result) == "相隔 25 pip，至少需要 50 pip"
    assert daily_skip("GBPUSD", result) == "相隔 2500 pip，至少需要 5000 pip"
    for symbol in ("XAUUSD", "BTCUSD"):
        assert daily_skip(symbol, result) == "相隔 0.25 价差，至少需要 0.5 价差"


@pytest.mark.parametrize("scoped", [True, False])
def test_workflow_scale_pause_resume_stop(database, account_id, market, tmp_path, scoped):
    from alerts import runtime_health
    from alerts.capabilities.context import CapabilityError
    from alerts.storage import Preference
    from alerts.trading import scale_engine, workflow_actions

    terminal = MockTerminal(tmp_path / "workflow-scale.db", snapshot().model_dump())
    try:
        q = arm(database, account_id, terminal, repeat="H4")
        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = db.get(m.Plan, q.plan_id)
            control = workflow_actions.control(db, plan)
            before = db.query(m.Command).count()
            now = now_ms()
            db.add(m.ConditionState(
                plan_id=plan.id, version=plan.version, step_id="pyramid",
                evidence=dict(status="ready", candidate={"mode": "repeat"},
                              repeat={"frozen": {"at": now}}, daily={"day": now},
                              last="1.0900", sizes=["0.01"], since=1),
            ))
            db.flush()

            rule = next(step["rule_id"] for step in db.get(m.Revision, (plan.id, plan.version)).spec["steps"]
                        if step["id"] == "pyramid") if scoped else None
            def status():
                return control.facts["add_rules"][rule] if scoped else control.facts["add"]

            def change(action, seq):
                return workflow_actions.change(db, acct, s.WorkflowControl(
                    account_id=acct.id, plan_id=plan.id, version=plan.version,
                    approved_version=plan.approved_version, control_seq=seq,
                    control=action, rule_id=rule, idempotency_key=f"scale-{action}-{seq}",
                ))

            start = control.sequence
            acct.snapshot = dict(acct.snapshot, broker_online=False)
            change("pause_add", start)
            assert plan.state == "active" and status() == "pause_add"
            assert scale_engine.fact(db, plan, "pyramid").evidence["paused"]
            with pytest.raises(CapabilityError) as stale:
                change("resume_add", start)
            assert stale.value.code == "VERSION_CONFLICT"
            with pytest.raises(CapabilityError) as offline:
                change("resume_add", control.sequence)
            assert offline.value.code == "NOT_READY"
            acct.snapshot = dict(acct.snapshot, broker_online=True)
            role = db.get(Preference, runtime_health.key("trading_management"))
            original = role.value
            role.value = dict(original, checked_at=now_ms() - original["stale_after_ms"] - 1)
            with pytest.raises(CapabilityError) as outdated:
                change("resume_add", control.sequence)
            assert outdated.value.code == "CLIENT_UPDATE_REQUIRED"
            assert control.sequence == start + 1 and status() == "pause_add"
            role.value = original
            change("resume_add", control.sequence)
            state = scale_engine.fact(db, plan, "pyramid").evidence
            assert not state["paused"] and state["repeat_from"] >= now
            assert state["closed_day"] == now and "candidate" not in state
            assert state["last"] == "1.0900" and state["sizes"] == ["0.01"]
            change("stop_add", control.sequence)
            with pytest.raises(CapabilityError) as stopped:
                change("resume_add", control.sequence)
            assert stopped.value.code == "PLAN_STOPPED"
            assert plan.state == "active" and status() == "stop_add"
            assert control.sequence == start + 3 and db.query(m.Command).count() == before
    finally:
        terminal.close()

def test_handoff_does_not_downgrade_a_stopped_rule():
    from alerts.trading.scale_engine import restrictive_control

    for controls in [("pause_add", "stop_add"), ("stop_add", "pause_add"), (None, "stop_add")]:
        assert restrictive_control(*controls) == "stop_add"
    assert restrictive_control("pause_add", None) == "pause_add"
    assert restrictive_control(None, None) is None
