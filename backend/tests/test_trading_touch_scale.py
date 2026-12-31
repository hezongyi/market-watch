"""One scale opportunity owns all its tickets, even after a restart."""

from decimal import Decimal as D

import pytest
from alerts.config import TicketTerms, settings
from alerts.storage import now_ms
from alerts.trading import bridge, management, service
from alerts.trading import models as m
from alerts.trading import scale_engine as engine
from alerts.trading import schemas as s
from sqlalchemy import select
from test_trading_handoff import handoff, prepare
from test_trading_management import roundtrip
from test_trading_revisions import quote
from test_trading_scale import account_id as account_id
from test_trading_scale import bar, rules, snapshot
from test_trading_scale import market as market

from adapters.mt4.agent.mock import MockTerminal


@pytest.mark.parametrize(
    ("sent", "result"),
    [
        (1, "fill"),
        (2, "fill"),
        (3, "fill"),
        (2, "mixed"),
        (1, "reject"),
        (1, "race"),
        (3, "pause"),
        (1, "unknown"),
        (1, "ownership"),
        (1, "disabled"),
        (1, "disable_before_dispatch"),
        (1, "quote"),
        (3, "fees"),
        (1, "capacity"),
    ],
)
def test_scale_batch(database, account_id, tmp_path, market, monkeypatch, sent, result):
    terminal = MockTerminal(tmp_path / "batch.db", snapshot().model_dump())
    _, target = handoff(database, account_id, terminal)
    monkeypatch.setattr(settings, "oms_touch_accounts", frozenset({account_id}))
    with database.begin() as db:
        acct = service.account(db, account_id)
        pos = db.scalar(select(m.Position))
        from alerts import runtime_health
        from alerts.storage import Preference

        heartbeat = db.get(Preference, runtime_health.key("trading_management"))
        heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 13}}
        q = prepare(db, acct, rules(pos, parts=3), pid=target.plan_id, version=1)
        service.apply_plan(db, acct, q)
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

    if result == "fees":
        monkeypatch.setattr(
            settings,
            "oms_ticket_terms",
            {account_id: TicketTerms(order_limit=4, minimum_fee={"EURUSD": "2"})},
        )
    if result == "capacity":
        monkeypatch.setattr(settings, "oms_ticket_terms", {account_id: TicketTerms(order_limit=3)})
        blocked = tick("1.09700")
        assert blocked["reason"] == "ORDER_CAPACITY" and not blocked.get("command")
        terminal.close()
        return
    state = tick("1.09700")
    openings = []
    for i in range(sent):
        if i:
            state = tick("1.09700")
        assert state["status"] == "submitted", state
        assert D(state["reservation"]["lots"]) == D(".10")
        if result == "fees":
            assert D(state["reservation"]["risk"]) == 58
        assert tick("1.09700")["command"] == state["command"]
        openings.append(state["opening"])
        frame, _ = roundtrip(database, account_id, terminal)
        assert frame["payload"]["order_type"] == "sell_stop"
        assert D(frame["payload"]["lots"]) == D([".03", ".03", ".04"][i])
    if sent == 3:
        state = tick("1.09700")
        assert state["status"] == "pending"
        assert D(state["reservation"]["lots"]) == D(".10")
    if result == "disable_before_dispatch":
        state = tick("1.09700")
        assert state["status"] == "submitted"
        monkeypatch.setattr(settings, "oms_touch_accounts", frozenset())
        with database.begin() as db:
            acct = service.account(db, account_id)
            assert not bridge.dispatch(db, acct, 1)
        terminal.close()
        return
    if result == "disabled":
        monkeypatch.setattr(settings, "oms_touch_accounts", frozenset())
        state = tick("1.09700")
        assert state["reason"] == "TOUCH_UNAVAILABLE" and state["command"] == openings[0]
    if result in {"pause", "disabled"}:
        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = db.get(m.Plan, q.plan_id)
            service.control_plan(
                db,
                acct,
                s.ControlPlan(
                    account_id=acct.id,
                    plan_id=plan.id,
                    version=plan.approved_version,
                    idempotency_key="batch-pause",
                    control="pause_entries",
                ),
            )
        for ticket in openings:
            tick("1.09700")
            frame, _ = roundtrip(database, account_id, terminal)
            assert frame["payload"]["action"] == "cancel"
            assert frame["payload"]["ticket"] == ticket
        assert not tick("1.09700").get("command")
        terminal.close()
        return
    if result == "quote":
        state = tick("1.09400")
        assert state["batch"]["hold"] and not state["batch"].get("triggered")
        assert tick("1.09700")["command"] == openings[0]
        terminal.close()
        return
    if result in {"ownership", "unknown"}:
        second = tick("1.09700")
        with database.begin() as db:
            acct = service.account(db, account_id)
            if result == "ownership":
                grant = engine.owner(db, acct, state["reference"])
                grant.ended_at = now_ms()
                db.flush()
                assert not bridge.dispatch(db, acct, 1)
                assert db.get(m.Command, second["command"]).state == "rejected"
            else:
                frame = bridge.dispatch(db, acct, 1)
                assert frame["command_id"] == second["command"]
                db.get(m.Command, second["command"]).state = "unknown"
        if result == "unknown":
            for _ in range(2):
                unresolved = tick("1.09700")
                assert unresolved["command"] == second["command"]
                assert D(unresolved["reservation"]["lots"]) == D(".10")
        terminal.close()
        return
    if result in {"reject", "race"}:
        state = tick("1.09700")
        assert state["status"] == "submitted"
        if result == "reject":
            with database.begin() as db:
                acct = service.account(db, account_id)
                frame = bridge.dispatch(db, acct, 1)
                bridge.receipt(
                    db,
                    acct,
                    1,
                    s.Receipt(
                        command_id=frame["command_id"],
                        state="rejected",
                        evidence={"reason": "MT4 error 130"},
                    ),
                )
            assert tick("1.09700")["status"] == "canceling"
            frame, _ = roundtrip(database, account_id, terminal)
            assert frame["payload"]["action"] == "cancel"
            assert not tick("1.09700").get("command")
            terminal.close()
            return
    monkeypatch.setattr("alerts.trading.order_target.verified_fill_time", lambda *a, **kw: now_ms())
    snap = terminal.snapshot()
    for order in snap["orders"]:
        if order["ticket"] in (openings[:1] if result == "mixed" else openings):
            order.update(status="position", order_type="sell")
            order.pop("expiration")
    with database.begin() as db:
        acct = service.account(db, account_id)
        for _ in range(3):
            snap.update(sequence=acct.sequence + 1, captured_at=now_ms())
            bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        if result == "race":
            assert not bridge.dispatch(db, acct, 1)
    for _ in range(2):
        state = tick("1.09700")
        if result == "mixed":
            assert state["batch"]["triggered"]
            assert state["pending"]["ticket"] == openings[1]
            assert state["status"] == "pending"
            assert state["reservation"]["count"] == 0
            assert D(state["reservation"]["lots"]) == D(".03")
            sent = 1
        else:
            assert not state.get("command"), state
        assert state["count"] == state["index"] == 1
        assert D(state["used_lots"]) == D([".03", ".06", ".10"][sent - 1])
    with database.begin() as db:
        acct = service.account(db, account_id)
        assert db.get(m.TradingGroup, state["group"]).adds == 1
        children = list(db.scalars(select(m.Position).where(m.Position.origin_key.in_(openings))))
        assert len(children) == sent
        for child in children:
            assert engine.owner(db, acct, child.id).plan_id == q.plan_id
    terminal.close()


@pytest.mark.parametrize(
    "patch",
    [
        dict(repeat="H4", daily=None),
        dict(once=dict(distance="1", ratio="1", confirmation="close")),
        dict(once=dict(distance="1", ratio="1", confirmation="intrabar", catch_up=True)),
    ],
)
def test_market_scale_denied(patch):
    from types import SimpleNamespace

    from alerts.capabilities.context import CapabilityError
    from alerts.trading.scale_review import parts
    from pydantic import ValidationError
    from test_trading_scale import policy

    raw = policy(**patch)
    with pytest.raises(ValidationError):
        s.ScalePolicy.model_validate(dict(raw, parts=1))
    old = s.ScalePolicy.model_validate(raw)
    assert parts(SimpleNamespace(touch=False), old) is None
    with pytest.raises(CapabilityError):
        parts(SimpleNamespace(touch=True), old)


def test_touch_parts_default():
    from types import SimpleNamespace

    from alerts.trading.scale_review import parts
    from test_trading_scale import policy

    spec = SimpleNamespace(touch=True)
    raw = policy(once=dict(distance="1", ratio="1", confirmation="intrabar"))
    assert parts(spec, s.ScalePolicy.model_validate(raw)) == 3
    assert parts(spec, s.ScalePolicy.model_validate(dict(raw, parts=2))) == 2
