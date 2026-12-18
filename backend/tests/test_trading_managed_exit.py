from copy import deepcopy
from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import bridge, managed_exit, management, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.domain import order_hash
from sqlalchemy import select
from test_trading_commands import snapshot
from test_trading_handoff import external_order, prepare
from test_trading_management import roundtrip
from test_trading_revisions import quote, spec

from adapters.mt4.agent.mock import MockTerminal

pytest_plugins = ("test_trading_commands",)


def action(alias, **values):
    return dict(symbol="EURUSD", rule_version="v1", max_loss_usd="10", max_spread="0.00030",
                max_deviation="0.00020", position_step=alias, **values)


def position(ticket, lots, **values):
    return {**external_order(ticket), "lots": lots, "profit": "100", "commission": "-2", "swap": "-1", **values}


def install(db, acct, orders, steps):
    initial = snapshot().model_dump()
    initial["orders"] = orders
    acct.snapshot = initial
    external = {f"p{i}": dict(ticket=o["ticket"], symbol=o["symbol"], expected_order_hash=order_hash(o),
                              lots_basis="adoption", risk_basis="adoption") for i, o in enumerate(orders[:2])}
    target = prepare(db, acct, dict(spec(), schema_version=2, external=external, steps=steps))
    service.apply_plan(db, acct, target)
    return initial, target


def test_tp_only_keeps_stop_and_needs_snapshot(database, account_id, tmp_path):
    steps = [dict(id="tp", module="protection", intent=action("p0", action="modify", tp="1.04000"))]
    with database.begin() as db:
        acct = service.account(db, account_id)
        initial, plan = install(db, acct, [position("10", "0.30", tp="1.05000")], steps)
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        assert frame["payload"]["tp"] == "1.04000"
        assert "sl" not in frame["payload"]
    terminal = MockTerminal(tmp_path / "tp.db", initial)
    receipt = terminal.execute(frame)
    with database.begin() as db:
        acct = service.account(db, account_id)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
        row = service.plan(db, acct, plan.plan_id)
        assert service.plan_view(db, row)["rules"][0]["state"] == "unverified"
        snap = terminal.snapshot()
        snap["sequence"] = acct.sequence + 1
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        fact, = service.plan_view(db, row)["rules"]
        assert fact["state"] == "completed"
        assert acct.snapshot["orders"][0]["sl"] == "1.10300"
        assert acct.snapshot["orders"][0]["tp"] == "1.04000"
    terminal.close()


def test_tp_receipt_that_changes_stop_stays_unknown(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        order = position("10", "0.30")
        install(db, acct, [order], [dict(id="tp", module="protection",
                                       intent=action("p0", action="modify", tp="1.04000"))])
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        evidence = dict(broker_verified=True, intent_hash=frame["intent_hash"],
                        order={**order, "tp": "1.04000", "sl": "0"})
        bridge.receipt(db, acct, 1, s.Receipt(command_id=frame["command_id"], state="succeeded", evidence=evidence))
        cmd = db.get(m.Command, frame["command_id"])
        assert cmd.state == "unknown"
        assert not bridge.dispatch(db, acct, 1)


def test_selected_fixed_exit_freezes_across_groups(database, account_id, tmp_path):
    steps = [dict(id="range", module="exit", trigger="p0", targets=["p0", "p1"], exit_scope="selected_positions",
                  target_lots={"p0": "0.20", "p1": "0.10"},
                  condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.04000"),
                  intent=action("p0", action="close"))]
    orders = [position("10", "0.30"), position("20", "0.40"), position("30", "0.50")]
    with database.begin() as db:
        acct = service.account(db, account_id)
        initial, plan = install(db, acct, orders, steps)
        assert len(set(db.scalars(select(m.Position.group_id)))) == 2
        quote(acct, "1.04000")
        management.tick(db, acct)
    terminal = MockTerminal(tmp_path / "batch.db", initial)
    first, _ = roundtrip(database, account_id, terminal)
    terminal.close()
    terminal = MockTerminal(tmp_path / "batch.db", initial)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.04030")
        management.tick(db, acct)
    second, _ = roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        row = db.get(m.ConditionState, (plan.plan_id, 1, "range"))
        assert row.evidence["confirmed"]
        assert all(target["confirmed"] for target in row.evidence["targets"])
        assert not bridge.dispatch(db, acct, 1)
    assert {f["payload"]["ticket"]: f["payload"]["lots"] for f in [first, second]} == {"10": "0.20", "20": "0.10"}
    assert sorted(Decimal(order["lots"]) for order in terminal.snapshot()["orders"]) == [
        Decimal("0.10"), Decimal("0.30"), Decimal("0.50")]
    terminal.close()


def test_group_oms_exit_waits_for_broker_tp_clearance(database, account_id, tmp_path):
    steps = [
        dict(id="clear", module="protection", intent=action("p0", action="modify", tp="0")),
        dict(id="range", module="exit", trigger="p0", targets=["p0", "p1"], exit_scope="selected_positions",
             condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.04000"),
             intent=action("p0", action="close", close_remaining=True)),
    ]
    with database.begin() as db:
        acct = service.account(db, account_id)
        initial, plan = install(db, acct, [position("10", "0.30", tp="1.04000"), position("20", "0.40")], steps)
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        assert frame["payload"]["action"] == "modify"
    terminal = MockTerminal(tmp_path / "clear.db", initial)
    receipt = terminal.execute(frame)
    with database.begin() as db:
        acct = service.account(db, account_id)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
        quote(acct, "1.04000")
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
        assert not db.get(m.ConditionState, (plan.plan_id, 1, "range"))
        snap = terminal.snapshot()
        snap["sequence"] = acct.sequence + 1
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        quote(acct, "1.04000")
        management.tick(db, acct)
    first, _ = roundtrip(database, account_id, terminal)
    assert first["payload"]["action"] == "close"
    terminal.close()


def test_group_keeps_confirmed_first_close_when_window_expires(database, account_id, tmp_path):
    step = dict(id="range", module="exit", trigger="p0", targets=["p0", "p1"], exit_scope="selected_positions",
                condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.04000"),
                intent=action("p0", action="close", close_remaining=True))
    with database.begin() as db:
        acct = service.account(db, account_id)
        initial, plan = install(db, acct, [position("10", "0.30"), position("20", "0.40")], [step])
        quote(acct, "1.04000")
        management.tick(db, acct)
    terminal = MockTerminal(tmp_path / "window.db", initial)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        row = db.get(m.ConditionState, (plan.plan_id, 1, "range"))
        row.evidence = {**row.evidence, "trigger": {**row.evidence["trigger"], "execution_deadline": now_ms()-1}}
        management.tick(db, acct)
        first, second = row.evidence["targets"]
        assert first["state"] == "succeeded" and first["confirmed"]
        assert second["state"] == "unsent" and "command_id" not in second
        assert row.evidence["window_missed"]
        assert db.get(m.Plan, plan.plan_id).state == "stopped"
        assert not bridge.dispatch(db, acct, 1)
    terminal.close()


def test_net_profit_uses_one_complete_snapshot(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        at = now_ms()
        orders = [position("10", "0.30"), position("20", "0.40", profit="20")]
        assert managed_exit.net_profit(acct, orders, at) == Decimal("114")
        del orders[0]["commission"]
        with pytest.raises(CapabilityError, match="费用"):
            managed_exit.net_profit(acct, orders, at)


def test_absolute_exit_waits_and_expires(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        at = now_ms()
        step = s.Step(id="timed", module="exit",
                      condition=dict(kind="at_time", source="managed_exit_v1",
                                     managed_exit=dict(execute_at=at + 1000, window_minutes=1)),
                      intent=action("p0", action="close", close_remaining=True))
        order = position("10", "0.30")
        assert managed_exit.evaluate(db, acct, step, order, at) is None
        evidence = managed_exit.evaluate(db, acct, step, order, at + 1000)
        assert evidence["execution_deadline"] == at + 61_000
        with pytest.raises(CapabilityError, match="窗口"):
            managed_exit.evaluate(db, acct, step, order, at + 61_000)


def test_candle_confirmation_and_relative_exit(database, account_id, monkeypatch):
    with database.begin() as db:
        acct = service.account(db, account_id)
        from alerts.composite_series import period

        at = period(now_ms(), "H4", "utc0")[0]
        candle = dict(composite_id="eur", revision_id="v1", calendar="utc0", timeframe="H4")
        start = at - 60 * 60_000
        bars = [dict(start=start - 10, end=start, close="1.0990", source_confirmed=True, complete=True),
                dict(start=start, end=at, close="1.1020", source_confirmed=True, complete=True)]
        monkeypatch.setattr(managed_exit, "candles", lambda *args, **kw: bars)
        monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *args: iter([]) if args[-2] == at else iter(
            [(bars[0]["start"], bars[0]["end"]), (bars[1]["start"], bars[1]["end"])]))
        order = position("10", "0.30", filled_at_utc=start - 5)
        base = dict(id="close", module="exit", intent=action("p0", action="close", close_remaining=True))
        level = s.Step(**base, condition=dict(kind="close_above", source="managed_exit_v1",
                       threshold="1.1020", managed_exit=dict(candle=candle)))
        assert managed_exit.evaluate(db, acct, level, order, at)["price"] == "1.1020"
        bars[1]["close"] = "1.1010"
        assert managed_exit.evaluate(db, acct, level, order, at) is None
        bars[1]["high"] = "1.1050"
        assert managed_exit.evaluate(db, acct, level, order, at) is None
        bars[1]["close"] = "1.1050"
        bars[1]["complete"] = False
        with pytest.raises(CapabilityError, match="最新收盘"):
            managed_exit.evaluate(db, acct, level, order, at)
        bars[1].update(close="1.1010", complete=True)
        relative = s.Step(**base, condition=dict(kind="after_bars", source="managed_exit_v1",
                          managed_exit=dict(candle=candle, after_bars=2, below_r="1")))
        bars[1]["end"] = at
        assert managed_exit.evaluate(db, acct, relative, order, at)["bar_end"] == at
        bars[1]["close"] = "1.0960"
        assert managed_exit.evaluate(db, acct, relative, order, at)["consume"] == "TIME_R_NOT_MET"
        bars[1]["complete"] = False
        with pytest.raises(CapabilityError, match="完整"):
            managed_exit.evaluate(db, acct, relative, order, at)


def test_trend_line_reads_back_to_old_anchor(database, account_id, monkeypatch):
    latest = [dict(start=index, end=index + 1, source_confirmed=True) for index in range(1000, 1512)]
    earlier = [dict(start=index, end=index + 1, source_confirmed=True) for index in range(-1000, 1000)]
    calls = []

    def page(_db, _source, _symbol, _at, count, *, before=None):
        calls.append((count, before))
        return latest if before is None else earlier

    monkeypatch.setattr(managed_exit, "candles", page)
    with database.begin() as db:
        bars = managed_exit.candles_covering(db, object(), "EURUSD", 2000, -5)
    assert bars[0]["start"] == -1000
    assert bars[-1]["start"] == 1511
    assert calls == [(512, None), (2000, 1000)]


def test_line_geometry_uses_bar_index_and_checks_prices():
    bars = [dict(start=start, source_confirmed=True, high=high) for start, high in
            [(0, "1.12"), (15, "1.11"), (200, "1.10"), (210, "1.08")]]
    points = [s.ExitLinePoint(start=0, field="high", price="1.12"),
              s.ExitLinePoint(start=200, field="high", price="1.10")]
    assert managed_exit.trend_price(bars, points) == Decimal("1.09")
    changed = deepcopy(bars)
    changed[0]["high"] = "1.16"
    with pytest.raises(CapabilityError, match="锚点价格"):
        managed_exit.trend_price(changed, points)


def test_trailing_tightens_subsequent_bar_once_and_preserves_tp(database, account_id, tmp_path, monkeypatch):
    candle = dict(composite_id="eur", revision_id="v1", calendar="ny17", timeframe="H4")
    bar = dict(start=now_ms()-14_400_000, end=now_ms()-1, high="1.095005", low="1.09000",
               source_confirmed=True, complete=True)
    monkeypatch.setattr(managed_exit, "candles", lambda *args, **kw: [bar])
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *args: iter([]))
    monkeypatch.setattr(service, "check_terminal", lambda *args: None)
    from alerts import history_retention
    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *args, **kwargs: None)
    steps = [dict(id="trail", module="protection",
                  condition=dict(kind="trail_after_r", source="managed_exit_v1", threshold="1",
                                 managed_exit=dict(candle=candle)),
                  intent=action("p0", action="modify", sl_policy="confirmed_trail_v1"))]
    with database.begin() as db:
        acct = service.account(db, account_id)
        initial, plan = install(db, acct, [position("10", "0.30", tp="1.04000")], steps)
        quote(acct, "1.09400")
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
        armed = db.scalar(select(m.Event).where(m.Event.kind=="trail_armed"))
        assert armed
    terminal = MockTerminal(tmp_path / "trail.db", initial)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09400")
        monkeypatch.setattr(management, "now_ms", lambda: armed.payload["observed_at"] + 6000)
        bar.update(end=armed.payload["observed_at"] + 1000)
        management.tick(db, acct)
    frame, receipt = roundtrip(database, account_id, terminal)
    assert frame["payload"]["sl"] == "1.09501"
    assert "tp" not in frame["payload"]
    assert receipt["evidence"]["order"]["tp"] == "1.04000"
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09400")
        monkeypatch.setattr(management, "now_ms", lambda: armed.payload["observed_at"] + 12000)
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
    terminal.close()
