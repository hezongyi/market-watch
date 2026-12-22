from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import bridge, management, market_basis, service
from alerts.trading.protection import activation, reference, stop_price
from alerts.trading.schemas import StopProtection
from test_trading_managed_exit import action, install, position, quote

pytest_plugins = ("test_trading_commands",)

RULE = dict(tick_size="0.00001", tick_value="1")
SHORT = dict(order_type="sell", open_price="1.10000", sl="1.10300", lots="0.30")


@pytest.mark.parametrize("sign", [-1, 1])
def test_targets(sign):
    anchor = dict(SHORT, order_type="buy" if sign == 1 else "sell", sl=str(Decimal("1.1")-sign*Decimal(".003")))
    policy = StopProtection(mode="lock", start="r", lock_r="0.5")
    key = "bid" if sign == 1 else "ask"
    assert activation(policy, anchor, {"observed_at": 1, key: str(Decimal("1.1")+sign*Decimal(".006"))}, "2")
    assert stop_price(policy, anchor, anchor, RULE) == Decimal("1.1")+sign*Decimal(".0015")
    with pytest.raises(CapabilityError):
        activation(policy, anchor, {}, "2")
    cost = StopProtection(mode="cost", start="r")
    with pytest.raises(CapabilityError):
        stop_price(cost, anchor, anchor, RULE)
    assert stop_price(cost, anchor, dict(anchor, commission="-1", swap="0.01"), RULE) == (
        Decimal("1.1")+sign*Decimal(".00004"))


@pytest.mark.parametrize("offset", range(4))
def test_reference(monkeypatch, offset):
    from alerts.trading import managed_exit
    bars = [dict(start=i, end=i+1, high=str(i+2), low=str(i+1), complete=True, source_confirmed=True)
            for i in range(4)]
    monkeypatch.setattr(managed_exit, "latest_complete_bar", lambda *args: bars[-1])
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda db, source, a, b: [(i,i+1) for i in range(a,b)])
    bar, _ = reference(None, None, bars, offset, 4)
    policy = StopProtection(mode="candle", offset=offset, atr="0.3")
    assert stop_price(policy, SHORT, SHORT, RULE, bar=bar, atr="0.00101") == Decimal(5-offset)+Decimal(".00031")
    bars[-1-offset]["complete"] = False
    with pytest.raises(CapabilityError):
        reference(None, None, bars, offset, 4)


@pytest.mark.parametrize(("policy","expected"), [
    (dict(mode="lock", start="r", lock_r="0.5"), "1.09850"),
    (dict(mode="distance", start="r", distance="0.00200"), "1.09600")])
def test_dispatch(database, account_id, monkeypatch, policy, expected):
    from alerts import history_retention
    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    steps = [dict(id="protect", module="protection",
                  condition=dict(kind="protection_v1", source="managed_exit_v1", threshold="2",
                                 managed_exit=dict(protection=policy)),
                  intent=action("p0", action="modify", sl_policy="confirmed_trail_v1"))]
    with database.begin() as db:
        acct = service.account(db, account_id)
        install(db, acct, [position("10", "0.30", tp="1.04000")], steps)
        quote(acct, "1.09400")
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        assert Decimal(frame["payload"]["sl"]) == Decimal(expected)
        assert not bridge.dispatch(db, acct, 1)


def test_portions():
    from alerts.trading.portions import quantities
    rule = dict(lot_step="0.01", lot_min="0.01", lot_max="100")
    def parts(lots):
        return quantities(Decimal(lots), 3, rule)
    assert list(map(sum, zip(parts(".30"), parts(".40"), strict=True))) == list(map(Decimal, [".23",".23",".24"]))
    assert parts(".05") == list(map(Decimal, [".01",".01",".03"]))
    with pytest.raises(CapabilityError):
        parts(".02")


@pytest.mark.parametrize("loss", [None, "sl", "tp", "transfer"])
def test_portion_execution(database, account_id, monkeypatch, tmp_path, loss):
    from alerts import history_retention
    from alerts.trading import models as m
    from sqlalchemy import select
    from test_trading_management import roundtrip

    from adapters.mt4.agent.mock import MockTerminal

    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    steps = [dict(id=f"exit{i}", module="exit", portions=3, trigger="p0", targets=["p0","p1"],
                  exit_scope="selected_positions", condition=dict(kind="at_or_above",source="mt4_r_v1",threshold=str(i)),
                  intent=action("p0",action="close")) for i in range(2,7)]
    with database.begin() as db:
        acct = service.account(db, account_id)
        initial, plan = install(db, acct, [position("10","0.30"),position("20","0.40")], steps)
        if loss == "transfer":
            from alerts.trading import positions, schemas
            from test_trading_handoff import transfer_spec

            items = positions.list_positions(db, acct, schemas.PositionQuery(account_id=account_id))["items"]
            assert len(items) == 2
            draft = service.save_plan(db, acct, schemas.SavePlan(account_id=acct.id, expected_version=0,
                idempotency_key="partial-transfer", spec=transfer_spec(items[0])))
            review = service.preview(db, acct, db.get(m.Plan, draft["id"]))
            assert "review_digest" not in review
            assert review["holdings"]["p1"]["issue"] == "SHARED_DEPENDENCY"
            return
    totals = []
    for i in range(6):
        with database.begin() as db:
            acct = service.account(db, account_id)
            quote(acct,"1.0907" if i==0 else "1.0800" if i==1 else "1.1000")
            management.tick(db, acct)
            assert len(list(db.scalars(select(m.Event).where(m.Event.kind=="portion_reserved")))) == (2 if i==0 else 3)
        terminal = MockTerminal(tmp_path/"batch.db", initial)
        if loss:
            from alerts.trading.schemas import Receipt
            with database.begin() as db:
                acct = service.account(db, account_id)
                frame = bridge.dispatch(db, acct, 1)
                data = terminal.execute(frame)
                terminal.close()
                data["evidence"]["remaining_order"][loss] = "1.02000"
                bridge.receipt(db, acct, 1, Receipt.model_validate(data))
                cmd = db.scalar(select(m.Command))
                assert cmd.state == "unknown"
                assert cmd.result["confirmation_violations"] == ["remainder_protection_mismatch"]
                management.tick(db, acct)
                assert not bridge.dispatch(db, acct, 1)
            return
        frame, _ = roundtrip(database, account_id, terminal)
        totals.append(Decimal(frame["payload"]["lots"]))
        terminal.close()
    assert [sum(totals[i:i+2]) for i in (0,2,4)] == list(map(Decimal, [".23",".23",".24"]))
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
        assert not [p for p in db.scalars(select(m.Position)) if p.status!="closed"]
        view = service.plan_view(db, db.scalar(select(m.Plan)))
        summary = view["allocation"]
        assert summary["completed"] == 3 and summary["conditions"] == 5 and summary["verified"]
        assert Decimal(summary["baseline"]) == Decimal(summary["confirmed"]) == Decimal("0.70")
        assert Decimal(summary["remaining"]) == Decimal(summary["pending"]) == 0
        acct.snapshot = {**acct.snapshot, "reconcile_next_snapshot": True}
        assert not service.plan_view(db, db.scalar(select(m.Plan)))["allocation"]["verified"]
        plan = db.scalar(select(m.Plan))
        plan.state = "archived"
        service.event(db, acct, "management_released", {}, plan_id=plan.id)
        db.flush()
        assert "allocation" not in service.plan_view(db, plan)
        rules = view["rules"]
        assert [r["state"] for r in rules] == ["completed"]*3 + ["skipped"]*2
        assert all(r["reason"] == "POSITION_CLOSED" for r in rules[3:])
        assert [Decimal(r["portion"]["progress"]["confirmed"]) for r in rules[:3]] == [
            Decimal(".23"), Decimal(".23"), Decimal(".24")]
        assert not any(Decimal(r["portion"]["progress"]["pending"]) for r in rules[:3])


def test_sma9_admission(database,account_id):
    from types import SimpleNamespace

    from alerts.storage import Preference
    from alerts.trading.boundaries import admission_key, require
    from alerts.trading.entry_signal import sma_pair
    from alerts.trading.schemas import Condition
    from test_trading_entry_signal import BAR
    bars = [dict(BAR,start=i,end=i+1,open=i+1,high=i+1,low=i+1,close=i+1) for i in range(10)]
    with pytest.raises(CapabilityError):
        sma_pair(bars[:9],9)
    assert sma_pair(bars,9)==(5,6)
    with database.begin() as db:
        acct = service.account(db,account_id)
        step = SimpleNamespace(condition=Condition(kind="boundary_v1",source="managed_exit_v1",
            managed_exit=dict(candle=dict(composite_id="eur",revision_id="v1",calendar="ny17",timeframe="H4"),
                boundary=dict(basis="sma9_v1",direction="below",confirmation="touch",stop="entry"))),
            module="protection",intent=SimpleNamespace(symbol="EURUSD"),defensive=None)
        evidence = dict(verified=True,receipt="demo",replay=True)
        db.add(Preference(key=f"entry-indicator:sma20_v1:{acct.id}:v1:EURUSD:H4",value=evidence))
        with pytest.raises(CapabilityError):
            require(db,acct,step)
        db.add(Preference(key=admission_key(acct,"v1","EURUSD","H4","protection","touch"),value=evidence))
        db.flush()
        require(db,acct,step)
        step.condition.managed_exit.boundary.confirmation="close"
        with pytest.raises(CapabilityError):
            require(db,acct,step)


def test_retest_restart():
    from json import dumps, loads

    from alerts.trading.boundaries import advance, crossing
    from alerts.trading.schemas import Boundary
    assert crossing("touch",-1,0) and not crossing("cross",-1,0)
    assert crossing("cross",0,1) and not crossing("touch",0,1)
    policy = Boundary(basis="trend",direction="above",confirmation="retest")
    def run(state, at, price, elapsed=0):
        return advance(policy, state, started=0, bar=dict(end=100,close="2"), prior=dict(close="1"),
                       level=Decimal("1.5"),live_level=Decimal("1.5"),previous=Decimal("1.5"),
                       quote=dict(observed_at=at,bid=price),side="bid",elapsed=elapsed)
    state, hit = run({},100,"1.4")
    assert not hit and state["armed"]==100
    state,hit = run(loads(dumps(state)),200,"1.6")
    assert not hit
    assert run(state,300,"1.5")[1]
    assert not run(state,300,"1.5",3)[1]
    assert not run(state,100000,"1.4")[1]


def test_exact_third():
    from types import SimpleNamespace

    from alerts.trading.exits import fractional_lots
    rule = dict(lot_step="0.01",lot_min="0.01")
    def amount(fraction):
        return fractional_lots(Decimal(".30"),Decimal(".30"),SimpleNamespace(original_fraction=fraction),rule)
    assert amount("1/3")==Decimal(".10")
    assert amount("0.33")==Decimal(".09")


def test_all_first_three_permutations(database, account_id, monkeypatch):
    from itertools import permutations

    from alerts import history_retention
    from alerts.trading import models as m
    from alerts.trading import portions
    from alerts.trading.schemas import PlanSpec
    from sqlalchemy import select

    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    steps = [dict(id=f"exit{i}", module="exit", portions=3, trigger="p0", targets=["p0"],
                  exit_scope="selected_positions", condition=dict(kind="at_or_above",source="mt4_r_v1",threshold=str(i)),
                  intent=action("p0",action="close")) for i in range(1,6)]
    with database.begin() as db:
        acct = service.account(db,account_id)
        _, query = install(db, acct, [position("10","0.30")], steps)
        plan = service.plan(db,acct,query.plan_id)
        rev = db.get(m.Revision,(plan.id,1))
        spec = PlanSpec.model_validate(rev.spec)
        at = rev.approved_at
        for seq in permutations(spec.steps,3):
            with db.begin_nested() as savepoint:
                for s in [seq[0], *seq, *spec.steps]:
                    portions.reserve(db,acct,plan,spec,[(s,{"observed_at":at})],at)
                events = db.scalars(select(m.Event).where(m.Event.kind=="portion_reserved").order_by(m.Event.source_key))
                assert [e.payload["rule_id"] for e in events] == [s.rule_id for s in seq]
                savepoint.rollback()

def test_progress_counts_only_confirmed_fills():
    from types import SimpleNamespace

    from alerts.trading.portions import progress

    part = {"amounts":{"a":"0.10","b":"0.13"}}
    commands = {"a":SimpleNamespace(state="succeeded"), "b":SimpleNamespace(state="unknown")}
    targets = [dict(close_lots="0.10",command_id="a",confirmed=True), dict(close_lots="0.13",command_id="b")]
    result = progress(part,targets,commands)
    assert result["confirmed"] == "0.10" and result["pending"] == "0.13"
    commands["b"].state = "rejected"
    assert progress(part,targets,commands)["failed"] == "0.13"
    assert progress(part,targets[:1],commands)["unsent"] == "0.13"


def test_expired_reservation_keeps_independent_protection(database, account_id, monkeypatch):
    from alerts import history_retention
    from alerts.trading import models as m
    from alerts.trading import portions
    from alerts.trading.schemas import PlanSpec

    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    steps = [dict(id="part", module="exit", portions=3, trigger="p0", targets=["p0"],
                  exit_scope="selected_positions", condition=dict(kind="at_or_above",source="mt4_r_v1",threshold="1"),
                  intent=action("p0",action="close")),
             dict(id="protect", module="protection",
                  condition=dict(kind="protection_v1", source="managed_exit_v1", threshold="2",
                                 managed_exit=dict(protection=dict(mode="lock",start="r",lock_r="0.5"))),
                  intent=action("p0", action="modify", sl_policy="confirmed_trail_v1"))]
    with database.begin() as db:
        acct = service.account(db, account_id)
        _, q = install(db, acct, [position("10", "0.30")], steps)
        plan = service.plan(db, acct, q.plan_id)
        rev = db.get(m.Revision,(plan.id,1))
        spec = PlanSpec.model_validate(rev.spec)
        old = rev.approved_at-60000
        portions.reserve(db,acct,plan,spec,[(spec.steps[0],{"observed_at":old})],old)
        management.tick(db,acct)
        assert plan.state == "paused_entries" and portions.blocked(db,plan,spec)
        quote(acct,"1.09400")
        management.tick(db,acct)
        assert bridge.dispatch(db,acct,1)["payload"]["action"] == "modify"


def test_sma_reference_change_does_not_create_touch():
    from alerts.trading.boundaries import advance
    from alerts.trading.schemas import Boundary

    policy = Boundary(basis="sma9_v1",direction="below",confirmation="touch",stop="entry")

    def observe(state, stamp, price, level, at):
        return advance(policy, state, started=0, bar=dict(end=stamp), prior={}, level=Decimal(level),
                       live_level=Decimal(level),previous=None,quote=dict(observed_at=at,bid=price),
                       side="bid",elapsed=0)
    state, hit = observe({},100,"1.20","1.10",101)
    assert not hit
    state, hit = observe(state,200,"1.15","1.17",201)
    assert not hit
    state, hit = observe(state,200,"1.20","1.17",202)
    assert not hit
    state, hit = observe(state,200,"1.17","1.17",203)
    assert hit["price"] == "1.17"


@pytest.mark.parametrize("count,failure", [(2,None),(3,None),(2,"expired"),(3,"rejected")])
def test_approved_reallocation(database,account_id,tmp_path,monkeypatch,count,failure):
    from alerts import history_retention
    from alerts.trading import models as m
    from alerts.trading import positions, schemas
    from sqlalchemy import select
    from test_trading_handoff import prepare, transfer_spec
    from test_trading_management import roundtrip

    from adapters.mt4.agent.mock import MockTerminal

    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])

    def step(alias, n, threshold):
        return dict(id="exit"+str(threshold), module="exit", portions=n, trigger=alias, targets=[alias],
                    exit_scope="selected_positions", condition=dict(kind="at_or_above",source="mt4_r_v1",
                    threshold=str(threshold)),intent=action(alias,action="close"))
    with database.begin() as db:
        acct = service.account(db,account_id)
        initial,original = install(db,acct,[position("10","0.32")],[step("p0",3,1)])
        quote(acct,"1.09400")
        management.tick(db,acct)
    if failure:
        with database.begin() as db:
            cmd=db.scalar(select(m.Command))
            cmd.state=failure
            if failure=="rejected":
                cmd.generation=1
                cmd.result={"reason":"broker_rejected"}
            else:
                cmd.result={"not_submitted":True}
    else:
        terminal = MockTerminal(tmp_path/"reset.db", initial)
        frame,_ = roundtrip(database,account_id,terminal)
        terminal.close()
        assert Decimal(frame["payload"]["lots"])==Decimal(".10")
    with database.begin() as db:
        acct = service.account(db,account_id)
        management.tick(db,acct)
        item, = positions.list_positions(db,acct,schemas.PositionQuery(account_id=account_id))["items"]
        body=transfer_spec(item)
        body["steps"]=[step("p1",count,3)]
        q=prepare(db,acct,body)
        assert not db.scalar(select(m.Event).where(m.Event.kind=="portion_reset"))
        service.apply_plan(db,acct,q)
        previous = service.plan_view(db, db.get(m.Plan,original.plan_id))["allocation"]
        assert previous["historical"] and previous["count"] == 3
        assert Decimal(previous["confirmed"]) == (0 if failure else Decimal(".10"))
        assert bool(db.scalar(select(m.Event).where(m.Event.kind=="portion_reset"))) == (count==2 or bool(failure))
        quote(acct,"1.09000")
        management.tick(db,acct)
        frame=bridge.dispatch(db,acct,1)
        assert Decimal(frame["payload"]["lots"])==Decimal(".16" if failure and count==2 else ".11" if count==2 else ".10")

def test_boundary_lock_rejects_unknown_original_r():
    with pytest.raises(CapabilityError) as err:
        stop_price(StopProtection(mode="lock",start="r",lock_r="1"),
                   dict(SHORT,risk_sl=None,risk_basis="unknown"),SHORT,RULE)
    assert err.value.code=="ORIGINAL_R_UNKNOWN"


@pytest.mark.parametrize("early",[True,False])
def test_full_exit_preempts_second_portion_ticket(database,account_id,monkeypatch,tmp_path,early):
    from alerts import history_retention
    from alerts.trading import models as m
    from test_trading_management import roundtrip

    from adapters.mt4.agent.mock import MockTerminal

    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    common = dict(module="exit",trigger="p0",targets=["p0","p1"],exit_scope="selected_positions")
    steps = [dict(common,id="part",portions=3,condition=dict(kind="at_or_above",source="mt4_r_v1",threshold="1"),
                  intent=action("p0",action="close")),
             dict(common,id="flat",condition=dict(kind="at_or_above",source="mt4_r_v1",threshold="3"),
                  intent=action("p0",action="close",close_remaining=True))]
    with database.begin() as db:
        acct=service.account(db,account_id)
        initial,q=install(db,acct,[position("10","0.30"),position("20","0.30")],steps)
        from alerts.storage import now_ms
        quote(acct,"1.09000")
        old = acct.snapshot["quotes"]["EURUSD"]["observed_at"]
        binding = db.get(m.ConditionState,(q.plan_id,1,"p1"))
        binding.evidence = {**binding.evidence, "anchor":{**binding.evidence["anchor"],"filled_at_utc":old+1}}
        management.tick(db,acct)
        assert not db.get(m.ConditionState,(q.plan_id,1,"flat"))
        assert not db.get(m.ConditionState,(q.plan_id,1,"part"))
        assert not bridge.dispatch(db,acct,1)
        assert now_ms() >= old+1
        quote(acct,"1.09400")
        management.tick(db,acct)
    if early:
        with database.begin() as db:
            acct=service.account(db,account_id)
            quote(acct,"1.09000")
            management.tick(db,acct)
            assert db.get(m.ConditionState,(q.plan_id,1,"flat")).evidence["flat_signal"]
    terminal=MockTerminal(tmp_path/"priority.db",initial)
    frame,_=roundtrip(database,account_id,terminal)
    assert Decimal(frame["payload"]["lots"])==Decimal(".10")
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09400" if early else "1.09000")
        management.tick(db,acct)
        row=db.get(m.ConditionState,(q.plan_id,1,"part"))
        assert row.evidence["consumed"] and row.evidence["targets"][0]["confirmed"]
    frame,_=roundtrip(database,account_id,terminal)
    assert Decimal(frame["payload"]["lots"]) in {Decimal(".20"),Decimal(".30")}
    terminal.close()


def test_net_profit_portion_waits_for_post_receipt_snapshot(database,account_id,monkeypatch):
    from alerts import history_retention
    from alerts.trading import models as m

    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    steps = [dict(id="net",module="exit",trigger="p0",targets=["p0","p1"],exit_scope="selected_positions",
                  portions=3,condition=dict(kind="net_profit",source="managed_exit_v1",threshold="500",managed_exit={}),
                  intent=action("p0",action="close"))]
    with database.begin() as db:
        acct=service.account(db,account_id)
        _,q=install(db,acct,[position("10","0.30"),position("20","0.30")],steps)
        snap=acct.snapshot
        acct.snapshot={**snap,"reconcile_next_snapshot":{"at":acct.observed_at,"order":snap["orders"][0]}}
        management.tick(db,acct)
        assert db.get(m.Plan,q.plan_id).state=="active"
        from alerts.storage import now_ms
        acct.snapshot={**snap,"captured_at":now_ms(),"orders":[{**o,"profit":"300"} for o in snap["orders"]]}
        management.tick(db,acct)
        assert bridge.dispatch(db,acct,1)["payload"]["action"]=="close"


def test_pending_stop_remembers_best_price_after_restart(database,account_id,monkeypatch):
    from alerts import history_retention
    from alerts.trading import models as m

    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "sources", lambda db, acct, symbols: {
        "EURUSD": dict(composite_id="mt4-btc:test", revision_id="rev", calendar="utc0")})
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    steps = [dict(id="protect", module="protection",
                  condition=dict(kind="protection_v1", source="managed_exit_v1",
                                 managed_exit=dict(protection=dict(mode="distance",distance="0.00200"))),
                  intent=action("p0", action="modify", sl_policy="confirmed_trail_v1"))]
    with database.begin() as db:
        acct=service.account(db,account_id)
        _,q=install(db,acct,[position("10","0.30")],steps)
        quote(acct,"1.09400")
        management.tick(db,acct)
        assert bridge.dispatch(db,acct,1)
    for price in ("1.09300","1.09350"):
        with database.begin() as db:
            acct=service.account(db,account_id)
            quote(acct,price)
            management.tick(db,acct)
            assert not bridge.dispatch(db,acct,1)
            row=db.get(m.ConditionState,(q.plan_id,1,"protect"))
            assert Decimal(row.evidence["extreme"]["price"])==Decimal("1.09300")


def test_unknown_r_at_boundary_review(database, account_id):
    from alerts.trading import revisions
    from alerts.trading.schemas import Step

    step = Step(id="lock",module="protection",condition=dict(kind="boundary_v1",source="managed_exit_v1",
        managed_exit=dict(candle=dict(composite_id="eur",revision_id="v1",calendar="ny17",timeframe="H4"),
            boundary=dict(basis="price",price="1.09",direction="below",confirmation="close",stop="lock",target="1"))),
        intent=action("p0",action="modify",sl_policy="confirmed_trail_v1"))
    with database.begin() as db:
        acct=service.account(db,account_id)
        with pytest.raises(CapabilityError) as error:
            revisions.check_action(acct,0,dict(SHORT,risk_sl=None,risk_basis="unknown"),SHORT,step,
                                   Decimal(".30"),set(),{}, {},db=db)
        assert error.value.code=="ORIGINAL_R_UNKNOWN"


def test_sma_replay_rejects_gaps_and_counts_strict_crossings():
    from test_trading_entry_signal import BAR

    from scripts.oms_sma9_replay import compare

    bars = [dict(BAR,start=i,end=i+1,close=str(price)) for i,price in enumerate([1]*9+[2,1])]
    result=compare(bars, lambda left,right: True)
    assert result["latest_ready"] and result["comparable"]==2
    assert result["above"]==result["below"]==1
    bars[-1]["start"]+=1
    bars[-1]["end"]+=1
    result=compare(bars,lambda left,right: True)
    assert not result["latest_ready"] and result["missing_period"]==1
    assert compare(bars,lambda left,right: False)["latest_ready"]
    bars[2]["complete"]=False
    assert compare(bars,lambda left,right: False)["incomplete"]==2
