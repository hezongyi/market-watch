"""Public plan lifecycle and broker outcomes for unified exits."""
from decimal import Decimal

import pytest
from alerts.trading import bridge, management, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.domain import order_hash
from sqlalchemy import select
from test_trading_commands import snapshot
from test_trading_handoff import prepare
from test_trading_managed_exit import action, position
from test_trading_management import roundtrip
from test_trading_revisions import quote, spec

from adapters.mt4.agent.mock import MockTerminal

pytest_plugins = ("test_trading_commands",)


def scope_spec(orders, existing):
    external = {
        key: dict(ticket=order["ticket"], symbol=order["symbol"], expected_order_hash=order_hash(order),
                  lots_basis="adoption", risk_basis="adoption")
        for key, order in orders.items() if key not in existing
    }
    definition = dict(symbol="EURUSD", side="sell", hours=24, rules=[
        dict(group=True, group_key="flat", unit="below", action="all", value="1.04000")
    ])
    step = dict(id="flat", module="exit", trigger="a", targets=list(orders), exit_scope="selected_positions",
                condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.04000"),
                intent=action("a", action="close", close_remaining=True))
    return dict(spec(), schema_version=2, management_rules=definition, external=external, positions=existing,
                steps=[step] if orders else [])


@pytest.mark.parametrize("sequential", [False, True])
def test_join_then_exit_once_on_rebound(database, account_id, tmp_path, sequential):
    orders = {"a":position("10", "0.30"), "b":position("20", "0.40")}
    initial = dict(snapshot().model_dump(), orders=list(orders.values()))
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = initial
        draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="empty", spec=scope_spec({}, {})))
        pid = draft["id"]
        existing = {}
        if sequential:
            first = prepare(db, acct, scope_spec({"a":orders["a"]}, {}), pid=pid, version=1)
            result = service.apply_plan(db, acct, first)
            existing["a"] = result["managed_positions"][0]["position_id"]
        request = prepare(db, acct, scope_spec(orders, existing), pid=pid, version=2 if sequential else 1)
        review = service.preview(db, acct, db.get(m.Plan, pid))
        change = review["steps"][0]["scope_change"]
        assert change["previous_count"] == int(sequential)
        assert Decimal(change["previous_lots"]) == (Decimal("0.30") if sequential else 0)
        assert change["count"] == 2 and Decimal(change["lots"]) == Decimal("0.70")
        result = service.idempotent(db, acct, request, service.apply_plan)
        assert result == service.idempotent(db, acct, request, service.apply_plan)
        assert len(result["rules"]) == 1
        assert "平清 2 笔，共 0.70 手" in result["watch"]["next"]
        quote(acct, "1.04000")
        management.tick(db, acct)
    terminal = MockTerminal(tmp_path / "demo.db", initial)
    first, _ = roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.04030")
        management.tick(db, acct)
    second, _ = roundtrip(database, account_id, terminal)
    assert {item["payload"]["ticket"] for item in (first, second)} == {"10", "20"}
    assert not terminal.snapshot()["orders"]
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
        assert len(list(db.scalars(select(m.Command)))) == 2
    terminal.close()


@pytest.fixture
def market(monkeypatch):
    from alerts import history_retention
    from alerts.trading import market_basis

    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **kw: None)
    monkeypatch.setattr(market_basis, "sources", lambda *a: {
        "EURUSD":dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])


@pytest.mark.parametrize("kind", ["all", "fixed", "part", "portion", "group", "expired", "protected"])
def test_latched_drawdown_during_outage(database, account_id, market, kind, monkeypatch):
    from test_trading_managed_exit import install

    grouped = kind in {"portion", "group"}
    step = dict(id="profit", module="exit", exit_window_seconds=30,
                condition=dict(kind="drawdown_r", threshold="3", source="managed_exit_v1",
                               managed_exit=dict(drawdown_r="1")),
                intent=action("p0", action="close"))
    if grouped:
        step.update(trigger="p0", targets=["p0", "p1"], exit_scope="selected_positions")
    if kind == "portion":
        step["portions"] = 3
    elif kind == "fixed":
        step["intent"]["lots"] = "0.20"
    elif kind == "part":
        step["intent"]["original_fraction"] = "0.5"
    else:
        step["intent"]["close_remaining"] = True
    orders = [position("10","0.30"), position("20","0.40")] if grouped else [position("10","0.30")]
    with database.begin() as db:
        acct = service.account(db, account_id)
        steps=[step]
        if kind=="protected":
            steps.append(dict(id="protect",module="protection",
                         condition=dict(kind="protection_v1",source="managed_exit_v1",threshold="2",
                            managed_exit=dict(protection=dict(mode="lock",start="r",lock_r="0.5"))),
                         intent=action("p0",action="modify",sl_policy="confirmed_trail_v1")))
        _, request = install(db, acct, orders, steps)
        key = (request.plan_id, 1, "profit")
        assert not db.get(m.ConditionState, key)
        acct.snapshot = {**acct.snapshot,"broker_online":False}

    for ask in ["1.09130", "1.09700", "1.08920", "1.09220", "1.08800"]:
        with database.begin() as db:
            acct = service.account(db, account_id)
            quote(acct, ask)
            management.tick(db, acct)
            state = db.get(m.ConditionState, key).evidence
            if ask in {"1.09130","1.09700"}:
                assert "peak" not in state["drawdown"]
            assert not db.scalar(select(m.Command))
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot,"broker_online":True}
        state = db.get(m.ConditionState, key).evidence
        signal = state["portion"]["trigger"] if kind == "portion" else state["exit_signal"]
        assert Decimal(signal["peak_r"]) == Decimal("3.6")
        assert Decimal(signal["current_r"]) == Decimal("2.6")
        assert signal["execution_deadline"] == signal["observed_at"] + 30000
        if kind == "expired":
            monkeypatch.setattr(management, "now_ms", lambda:signal["execution_deadline"])
            monkeypatch.setattr(management, "blockers", lambda *a:[])
        management.tick(db, acct)
        if kind == "expired":
            assert not db.scalar(select(m.Command))
            assert db.get(m.ConditionState, key).evidence["window_missed"]
            return
        frame = bridge.dispatch(db, acct, 1)
        assert frame and frame["payload"]["action"] == "close"
        if not grouped:
            expected = {"fixed":"0.20", "part":"0.15", "all":"0.30","protected":"0.30"}
            assert Decimal(frame["payload"]["lots"]) == Decimal(expected[kind])
        management.tick(db, acct)
        assert len(list(db.scalars(select(m.Command)))) == 1

@pytest.mark.parametrize("mode",["reject","deviation","unsent","second","external","manual","transfer","reallocated"])
def test_retry_only_failed_leg(database,account_id,market,tmp_path,mode,monkeypatch):
    from alerts.trading import portion_retry
    from test_trading_managed_exit import install

    step = dict(module="exit",trigger="p0",targets=["p0","p1"],exit_scope="selected_positions",
                id="part",portions=3,condition=dict(kind="at_or_above",source="mt4_r_v1",threshold="1"),
                intent=action("p0",action="close"))
    with database.begin() as db:
        acct=service.account(db,account_id)
        steps=[step]
        if mode=="second":
            steps.append(dict(step,id="part2",condition=dict(step["condition"],threshold="1.5")))
        initial,q=install(db,acct,[position("10","0.30"),position("20","0.40")],steps)
        quote(acct,"1.09400")
        management.tick(db,acct)
    terminal=MockTerminal(tmp_path/"retry.db",initial)
    first,_=roundtrip(database,account_id,terminal)
    assert Decimal(first["payload"]["lots"]) in (Decimal(".10"),Decimal(".13"))
    with database.begin() as db:
        acct=service.account(db,account_id)
        if mode=="external":
            row=db.get(m.ConditionState,(q.plan_id,1,"part"))
            pos=db.get(m.Position,row.evidence["targets"][1]["position_id"])
            pos.status="closed"
            pos.remaining_lots="0"
            db.flush()
            management.tick(db,acct)
            assert row.evidence.get("portion_blocked") and not row.evidence.get("confirmed")
            assert len(list(db.scalars(select(m.Command))))==1
            terminal.close()
            return
        if mode=="unsent":
            from alerts.trading import group_exit
            state=db.get(m.ConditionState,(q.plan_id,1,"part"))
            monkeypatch.setattr(group_exit,"now_ms",lambda:state.evidence["trigger"]["execution_deadline"])
        management.tick(db,acct)
        cmd=db.scalar(select(m.Command).where(m.Command.state=="accepted"))
        if mode=="unsent":
            assert cmd is None
            monkeypatch.undo()
        else:
            cmd.state="rejected"
            cmd.generation=1
            cmd.result={"reason":"broker_rejected"}
            db.flush()
            management.tick(db,acct)
        req=s.RetryReview(account_id=account_id,plan_id=q.plan_id,version=1,step_id="part",command_id=cmd.id if cmd else "unsent")
    with database.begin() as db:
        acct=service.account(db,account_id)
        reviewed=portion_retry.review(db,acct,req)
        approval=s.RetryApproval(**req.model_dump(),idempotency_key="retry-test",
                                 **{k:reviewed[k] for k in ("price","deadline","digest")})
        if mode in {"manual","transfer","reallocated"}:
            from alerts.capabilities.context import CapabilityError
            from alerts.trading.revisions import owner
            state=db.get(m.ConditionState,(q.plan_id,1,"part"))
            pid=next(t["position_id"] for t in state.evidence["targets"] if not t.get("confirmed"))
            if mode=="manual":
                db.get(m.Position,pid).remaining_lots="0.01"
            elif mode=="transfer":
                owner(db,acct,pid).generation+=1
            else:
                db.get(m.Plan,q.plan_id).version+=1
            db.flush()
            with pytest.raises(CapabilityError) as error:
                portion_retry.approve_retry(db,acct,approval)
            assert error.value.code in {"MANAGEMENT_CONFLICT","VERSION_CONFLICT"}
            assert len(list(db.scalars(select(m.Command))))==2
            terminal.close()
            return
        result=service.idempotent(db,acct,approval,portion_retry.approve_retry)
        assert result==service.idempotent(db,acct,approval,portion_retry.approve_retry)
    if mode=="deviation":
        with database.begin() as db:
            acct=service.account(db,account_id)
            quote(acct,"1.08000")
            assert bridge.dispatch(db,acct,1) is None
            assert db.get(m.Command,result["command_id"]).state=="rejected"
        terminal.close()
        return
    second,_=roundtrip(database,account_id,terminal)
    assert second["payload"]["ticket"]!=first["payload"]["ticket"]
    assert Decimal(second["payload"]["lots"])+Decimal(first["payload"]["lots"])==Decimal(".23")
    with database.begin() as db:
        acct=service.account(db,account_id)
        management.tick(db,acct)
        row=db.get(m.ConditionState,(q.plan_id,1,"part"))
        assert row.evidence["confirmed"]
        summary=service.plan_view(db, db.get(m.Plan,q.plan_id))["allocation"]
        assert summary["completed"]==1 and Decimal(summary["confirmed"])==Decimal(".23")
        assert len(list(db.scalars(select(m.Command))))=={"unsent":2,"second":4}.get(mode,3)
        assert sum(Decimal(o["lots"]) for o in terminal.snapshot()["orders"])==Decimal(".47")
    terminal.close()


@pytest.mark.parametrize("value,skipped",[("100.49",False),("100.50",True)])
def test_confirm_fifth_bar_only(monkeypatch,value,skipped):
    from alerts.capabilities.context import CapabilityError
    from alerts.trading import managed_exit as exits
    slots=[(0,10),(10,20),(40,50),(50,60),(60,70)]
    bars=[dict(start=a,end=b,complete=True,source_confirmed=True,close=value) for a,b in slots]
    monkeypatch.setattr(exits,"scheduled_bars",lambda *args:iter(slots))
    monkeypatch.setattr(exits,"candles",lambda *args:[*bars])
    step=s.Step(id="fifth",module="exit",trigger="p0",targets=["p0","p1"],portions=3,
                exit_scope="selected_positions",exit_window_seconds=1800,
                condition=dict(kind="after_bars",source="managed_exit_v1",
                managed_exit=dict(after_bars=5,below_r="0.5",candle=dict(composite_id="data",
                revision_id="rev",calendar="utc0",timeframe="H4"))),intent=action("p0",action="close"))
    anchor=dict(order_type="buy",open_price="100",risk_sl="99",filled_at_utc=5)
    missing=bars.pop(1)
    with pytest.raises(CapabilityError,match="等待"):
        exits.evaluate(None,None,step,anchor,71,since=6)
    bars.insert(1,missing)
    outcome=exits.evaluate(None,None,step,anchor,71,since=6)
    assert bool(outcome.get("consume"))==skipped and outcome["observed_at"]==70
    with pytest.raises(CapabilityError):
        exits.evaluate(None,None,step,anchor,71,since=70)


@pytest.mark.parametrize("direction,expected",[("below","1.07439"),("above","1.07561")])
def test_freeze_atr_once(monkeypatch,direction,expected):
    from copy import deepcopy

    from alerts.trading import inputs, order_target
    from alerts.trading import managed_exit as exits
    monkeypatch.setattr(order_target,"contract",lambda *args:dict(tick_size="0.00001"))
    monkeypatch.setattr(exits,"candles",lambda *args:[dict(start=10)])
    monkeypatch.setattr(exits,"latest_complete_bar",lambda *args:dict(start=10))
    monkeypatch.setattr(inputs,"candle_capture_bar",lambda *a,**kw:dict(atr="0.00201",history_revision="rev"))
    step=dict(id="price",module="exit",exit_window_seconds=30,
              exit_offset=dict(base="1.07500",timeframe="H4",multiplier="0.3"),
              condition=dict(kind="at_or_"+direction,threshold="1.07500",source="mt4_exit_v1",
                             market=dict(composite_id="data",revision_id="rev",calendar="utc0",history_version_id="h")),
              intent=action("p0",action="close",close_remaining=True))
    body={"steps":[step]}
    exits.bind_offsets(None,None,body,{},24)
    assert step["condition"]["threshold"]==expected
    assert step["exit_offset"]["reference"]["start"]==10
    monkeypatch.setattr(inputs,"candle_capture_bar",lambda *a,**kw:pytest.fail("refroze ATR"))
    exits.bind_offsets(None,None,body,deepcopy(body),48)


def test_queue_cap_and_template_rebinding():
    from alerts.trading import portions, templates
    body=scope_spec({"a":position("10","0.30"),"b":position("20","0.40")},{})
    body.pop("management_rules")
    body["steps"]=[dict(id="p"+str(n),module="exit",trigger="a",targets=["a","b"],
        exit_scope="selected_positions",portions=3,exit_window_seconds=30,
        condition=dict(kind="drawdown_r",source="managed_exit_v1",threshold=str(n),
            managed_exit=dict(drawdown_r="1")),intent=action("a",action="close")) for n in range(2,7)]
    plan=s.PlanSpec.model_validate(body)
    assert portions.queue_review(plan)["exit_queue"]["maximum"]==6
    last=portions.queue_review(plan,[{"targets":[{"schedule":["0.10"]}]}])["exit_queue"]
    assert last["maximum"]==2 and last["remaining_portions"]==1
    assert [r["commands"] for r in last["rules"]]==[2,0,0,0,0]
    step=plan.steps[0]
    mapping={"a":"logical-a","b":"logical-b"}
    market=s.MarketBinding(composite_id="data",revision_id="r1",calendar="utc0",history_version_id="v1")
    step=step.model_copy(deep=True)
    step.condition.market=market
    keys={portions.signal_key(step,mapping)}
    legacy={portions.digest(portions._legacy_body(step,mapping))}
    step.exit_window_seconds=90
    step.condition.threshold="2.00"
    assert portions.consumed(step,mapping,keys)
    assert not portions.consumed(step,{**mapping,"a":"other"},keys)
    step.condition.market=market.model_copy(update={"revision_id":"r2"})
    assert not portions.consumed(step,mapping,keys)
    assert portions.consumed(step,mapping,legacy)
    recipe=templates.recipe(plan,[])
    assert len(recipe["slots"])==2
    assert "ticket" not in str(recipe) and "peak_r" not in str(recipe)
    templates.verify_instance(recipe,plan.steps)

@pytest.mark.parametrize("seconds",[29,30])
def test_window_limits_dispatch_not_receipt(database,account_id,market,tmp_path,monkeypatch,seconds):
    from test_trading_managed_exit import install

    step=dict(id="flat",module="exit",exit_window_seconds=30,
              condition=dict(kind="at_or_above",source="mt4_r_v1",threshold="1"),
              intent=action("p0",action="close",close_remaining=True))
    with database.begin() as db:
        acct=service.account(db,account_id)
        initial,q=install(db,acct,[position("10","0.30")],[step])
        quote(acct,"1.09400")
        management.tick(db,acct)
        state=db.get(m.ConditionState,(q.plan_id,1,"flat"))
        at=state.evidence["exit_signal"]["observed_at"]
        assert db.scalar(select(m.Command)).expires_at==at+30000
    terminal=MockTerminal(tmp_path/"window.db",initial)
    with database.begin() as db:
        acct=service.account(db,account_id)
        current=at+seconds*1000
        monkeypatch.setattr(bridge,"now_ms",lambda:current)
        acct.observed_at=current
        quote_now={**acct.snapshot["quotes"]["EURUSD"],"observed_at":current}
        acct.snapshot={**acct.snapshot,"captured_at":current,"quotes":{"EURUSD":quote_now}}
        frame=bridge.dispatch(db,acct,1)
        if seconds==30:
            assert not frame and db.scalar(select(m.Command)).state=="expired"
            terminal.close()
            return
        assert frame
    result=terminal.execute(frame)
    terminal.close()
    current=at+31000
    with database.begin() as db:
        acct=service.account(db,account_id)
        bridge.receipt(db,acct,1,s.Receipt.model_validate(result))
        assert db.get(m.Command,frame["command_id"]).state=="succeeded"
        assert not bridge.dispatch(db,acct,1)


def test_group_approval_races_latched_order(database,account_id,market):
    from alerts.capabilities.context import CapabilityError

    orders={"a":position("10","0.30"),"b":position("20","0.40")}
    with database.begin() as db:
        acct=service.account(db,account_id)
        acct.snapshot=dict(snapshot().model_dump(),orders=list(orders.values()))
        initial=scope_spec({"a":orders["a"]},{})
        initial["steps"][0]["exit_window_seconds"]=30
        first=prepare(db,acct,initial)
        applied=service.apply_plan(db,acct,first)
        next_spec=scope_spec(orders,{"a":applied["managed_positions"][0]["position_id"]})
        next_spec["steps"][0]["exit_window_seconds"]=30
        req=prepare(db,acct,next_spec,pid=first.plan_id,version=1)
        quote(acct,"1.04000")
        management.tick(db,acct)
        cmd=db.scalar(select(m.Command))
        assert cmd and cmd.payload["ticket"]=="10"
        with pytest.raises(CapabilityError):
            service.apply_plan(db,acct,req)
        assert db.get(m.Plan,first.plan_id).approved_version==1


def test_close_replay_waits_for_gap_then_uses_first_match(monkeypatch):
    from alerts.capabilities.context import CapabilityError
    from alerts.trading import managed_exit as exits

    slots=[(0,10),(10,20),(40,50)]
    bars=[dict(start=a,end=b,complete=True,source_confirmed=True,close=v)
          for (a,b),v in zip(slots,["1.11","1.10","1.09"],strict=True)]
    monkeypatch.setattr(exits,"scheduled_bars",lambda *args:iter(slots))
    monkeypatch.setattr(exits,"candles_covering",lambda *args:bars)
    step=s.Step(id="close",module="exit",exit_window_seconds=1800,
                condition=dict(kind="close_below",threshold="1.10",source="managed_exit_v1",
                managed_exit=dict(candle=dict(composite_id="data",revision_id="rev",calendar="utc0",timeframe="H4"))),
                intent=action("p0",action="close",close_remaining=True))
    missing=bars.pop(1)
    with pytest.raises(CapabilityError):
        exits.closed_signal(None,None,step,1,51,0)
    bars.insert(1,missing)
    assert exits.closed_signal(None,None,step,1,51,0)["observed_at"]==20
    assert exits.closed_signal(None,None,step,20,51,0)["observed_at"]==50


def test_legacy_portion_keys_rebuilt_from_approved_revision(database, account_id):
    from alerts.trading import portions

    candle=dict(composite_id="data",revision_id="r1",calendar="utc0",timeframe="H4")
    old=s.Step(id="historic",module="exit",trigger="p0",targets=["p0"],portions=3,
               exit_scope="selected_positions",intent=action("p0",action="close"),
               condition=dict(kind="close_above",source="managed_exit_v1",threshold="1.10",
                              managed_exit=dict(candle=candle,window_minutes=5)))
    key=portions.digest(portions._legacy_body(old,{}))
    with database.begin() as db:
        acct=service.account(db,account_id)
        plan=m.Plan(account_id=account_id,approved_version=1,version=1)
        db.add(plan)
        db.flush()
        db.add(m.Revision(account_id=account_id,plan_id=plan.id,version=1,approved_at=1,
                          spec={"steps":[old.model_dump(exclude_none=True)]},digest="d"*64))
        db.flush()
        db.add(m.ConditionState(plan_id=plan.id,version=1,step_id=old.id,evidence={"portion":{"signal_key":key}}))
        db.flush()
        aliases=portions._legacy_aliases(db,acct,{key})
        old.condition.managed_exit.window_minutes=30
        old.condition.threshold="1.100"
        assert portions.signal_key(old,{}) in aliases
        canonical=portions.signal_key(old,{})
        old.condition.threshold="1.11"
        assert portions.signal_key(old,{}) not in aliases
    old.condition=s.Condition(kind="boundary_v1",source="managed_exit_v1",managed_exit=dict(candle=candle,
        boundary=dict(basis="price",confirmation="close",direction="above",price="1.10")))
    before=portions.signal_key(old,{})
    assert before==canonical
    old.condition.managed_exit.boundary.price="1.100"
    assert portions.signal_key(old,{})==before
