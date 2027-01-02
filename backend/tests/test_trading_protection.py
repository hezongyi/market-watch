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


@pytest.mark.parametrize("frame", ["H1","M1"])
def test_short_frame_scoped_to_once_only(frame):
    from types import SimpleNamespace as NS

    from alerts.trading.entry_preparation import check_stop_account, rule_format
    from alerts.trading.schemas import Condition, ManagedExitTrigger
    candle=dict(timeframe=frame,calendar="ny17",revision_id="r",composite_id="c")
    base=dict(mode="candle",start="immediate",atr="0.3")
    with pytest.raises(ValueError):
        ManagedExitTrigger(candle=candle,protection=base)
    with pytest.raises(ValueError):
        ManagedExitTrigger(candle=candle,boundary=dict(basis="trend",direction="above",confirmation="cross"))
    guard=ManagedExitTrigger(candle=candle,protection=dict(base,once_at=1))
    condition = Condition(kind="protection_v1", source="managed_exit_v1", managed_exit=guard)
    step=NS(condition=condition,initial_stop_v1=None,capture_fixed_sl=None,intent=NS(position_step="entry"))
    spec=NS(steps=[step])
    assert rule_format(spec)==9
    check_stop_account(NS(identity={"environment":"demo"}),spec)
    if frame=="M1":
        with pytest.raises(CapabilityError):
            check_stop_account(NS(identity={"environment":"live"}),spec)
    with pytest.raises(CapabilityError) as err:
        check_stop_account(NS(identity={"environment":"demo"}),NS(steps=[step,step]))
    assert err.value.code=="DUPLICATE_PROTECTION"


@pytest.mark.parametrize("order_type,stop,expected", [
    ("sell","1.10300","1.10131"),("buy","1.09600","1.09869"),
    ("sell","1.10131",None),("buy","1.09900",None)])
def test_once_uses_original_m1_after_two_new_closes(database,account_id,monkeypatch,order_type,stop,expected):
    from types import SimpleNamespace as NS

    from alerts.trading import inputs, managed_exit, protection
    from alerts.trading import models as m
    from alerts.trading.schemas import Condition
    from sqlalchemy import select

    end=1_800_000_000_000
    start=end-60_000
    at=end+123_000
    source=dict(composite_id="eur",revision_id="v1",calendar="ny17")
    c=Condition(kind="protection_v1",source="managed_exit_v1",market=dict(source,history_version_id="h"),managed_exit=dict(
        candle=dict(source,timeframe="M1"),protection=dict(mode="candle",atr="0.3",once_at=1)))
    step=NS(id="protect",condition=c,intent=NS(symbol="EURUSD"),rule_id="guard")
    bar=dict(start=start,end=end,high="1.10100",low="1.09900",source_confirmed=True,complete=True)
    monkeypatch.setattr(managed_exit,"scheduled_bars",lambda db,src,a,b: (
        (t,t+60000) for t in range(a-a%60000,b-59999,60000)))
    def candles(db,src,symbol,now,count,*,before=None):
        assert before==end and now==at
        return [bar]
    monkeypatch.setattr(managed_exit,"candles",candles)
    monkeypatch.setattr(inputs,"candle_capture_bar",lambda *a,**kw:dict(bar=bar,atr="0.00101"))
    with database.begin() as db:
        acct=service.account(db,account_id)
        plan=m.Plan(account_id=acct.id,state="active",version=1,approved_version=1)
        db.add(plan)
        db.flush()
        db.add(m.Revision(account_id=acct.id,plan_id=plan.id,version=1,approved_at=start-1000,spec={},digest="v1"))
        db.flush()
        pos=NS(id="logical",ticket="35",anchor=dict(SHORT,order_type=order_type,sl=stop,filled_at_utc=start))
        order=dict(pos.anchor,tp="1.14000",ticket="35")
        def check(when):
            return protection.candidate(db,acct,plan,step,pos,order,RULE,"signal",when)
        assert not check(end-1)
        target=check(at)
        if expected:
            assert target["stop"]==expected
            assert check(at+1)==target
            order.update(ticket="36", sl="1.10200" if order_type=="sell" else "1.09700")
            new = check(at+2)
            assert new["ticket"]=="36" and new["previous_sl"]==order["sl"] and new["stop"]==expected
        else:
            assert not target and not check(at+1800000)
        proof=db.scalar(select(m.Event).where(m.Event.kind=="protection_frozen")).payload
        assert proof["bar_end"]==end and proof["ticket"]=="35" and proof["once_at"]==1
        assert proof["low"]=="1.09900" and proof["high"]=="1.10100" and proof["atr_period"]==14
        assert proof["atr_multiplier"]=="0.3" and proof["side"]==order_type


@pytest.mark.parametrize("frame, fill, number, close, maintenance", [
    ("H4", "09:59:59", 1, 10, False),
    ("H4", "10:00:00", 1, 14, False),
    ("H4", "10:00:03", 1, 14, False),
    ("H4", "10:00:03", 2, 18, False),
    ("H4", "09:59:59", 2, 18, True),
    ("H1", "10:00:03", 1, 11, False),
    ("D1", "10:00:03", 1, 22, False),
])
def test_guard_uses_actual_fill_and_only_scheduled_closes(frame, fill, number, close, maintenance):
    """Exercise the real NY17 calendar, changing from history to live at the 10:00 boundary."""
    from datetime import UTC, datetime
    from types import SimpleNamespace as NS

    from alerts.storage import (
        CompositeRevision,
        HistoryVersion,
        Instrument,
        MarketDataset,
        RealtimeMapping,
    )
    from alerts.trading.protection import nth_close

    def hour(value):
        return int(datetime(2026, 12, 7, value, tzinfo=UTC).timestamp() * 1000)

    closure = dict(start="2026-12-07T10:00:00Z", end="2026-12-07T14:00:00Z",
                   kind="maintenance", reason="fixture", source="https://example.org/schedule")
    rows = {
        (CompositeRevision, "r"): NS(history_version_id="h", mapping_id="m", seam=hour(10)),
        (HistoryVersion, "h"): NS(manifest={}),
        (RealtimeMapping, "m"): NS(target_dataset_id="t"),
        (MarketDataset, "t"): NS(instrument_id="eur"),
        (Instrument, "eur"): NS(calendar_profile=dict(revision="1", closures=[closure] if maintenance else [])),
    }
    db = NS(get=lambda model, key: rows[model, key])
    source = NS(calendar="ny17", revision_id="r", timeframe=frame)
    account = NS(identity={"archive_timezone": "UTC"})
    order = dict(open_time=f"2026.12.07 {fill}")
    assert nth_close(db, account, source, order, number, hour(close)-1) is None
    assert nth_close(db, account, source, order, number, hour(close)) == hour(close)


def test_ambiguous_or_conflicting_fill_times_block_once():
    from types import SimpleNamespace as NS

    from alerts.trading.protection import nth_close

    for tz,anchor in [
            (None,dict(open_time="2026.12.07 10:00:00")),
            ("America/New_York",dict(open_time="2026.11.01 01:15:00")),
            ("America/New_York",dict(open_time="2026.03.08 02:15:00")),
            ("UTC",dict(open_time="2026.12.07 10:00:03",filled_at_utc=1_700_000_000_000))]:
        with pytest.raises(CapabilityError) as exc:
            nth_close(None,NS(identity={"archive_timezone":tz} if tz else {}),None,anchor,1,1_800_000_000_000)
        assert exc.value.code=="FILL_TIME_UNKNOWN"


@pytest.mark.parametrize("outcome", [
    "preserved", "confirmed", "expired", "rejected", "unknown", "delayed_snapshot",
    "distance", "missed", "frozen_transfer", "distance_expired", "frozen_missed",
    "both_ready", "only_wider",
])
def test_guard_settlement_survives_handoff_and_restart(database, account_id, monkeypatch, tmp_path, outcome):
    """Actual dispatcher, terminal receipt and snapshot, with a deterministic closed candle."""
    from alerts import history_retention
    from alerts.storage import now_ms
    from alerts.trading import inputs, managed_exit, positions, protection, schemas
    from alerts.trading import models as m
    from sqlalchemy import select
    from test_trading_handoff import prepare, transfer_spec

    from adapters.mt4.agent.mock import MockTerminal

    keep = outcome == "preserved"
    source = dict(composite_id="eur", revision_id="rev", calendar="utc0")
    frame = dict(source, timeframe="H1")
    end = now_ms() - 1000
    bar = dict(start=end-3600000, end=end, high="1.10300" if keep else "1.10100",
               low="1.09700", source_confirmed=True, complete=True)
    closed = False

    def bind(db, acct, spec, **kwargs):
        for step in spec["steps"]:
            step["condition"]["market"] = dict(source, history_version_id="history")

    def scheduled(db, candle, left, right):
        if closed and outcome == "missed" and candle.timeframe == "H1":
            yield bar["start"] - 1800000, end - 1800000
        elif closed and left < end <= right:
            yield bar["start"], end

    monkeypatch.setattr(history_retention, "lock_reference_values", lambda *a, **k: None)
    monkeypatch.setattr(market_basis, "bind_levels", bind)
    monkeypatch.setattr(service, "check_terminal", lambda *a: None)
    monkeypatch.setattr(managed_exit, "scheduled_bars", scheduled)
    monkeypatch.setattr(market_basis, "reference_quote", lambda db, acct, sym, binding, at: acct.snapshot["quotes"][sym])
    monkeypatch.setattr(managed_exit, "candles", lambda *a, **k:[bar])
    monkeypatch.setattr(inputs, "candle_capture_bar", lambda *a, **k:dict(bar=bar, atr="0.00101"))
    steps = [dict(id="guard", module="protection", condition=dict(kind="protection_v1", source="managed_exit_v1",
                  managed_exit=dict(candle=frame, protection=dict(mode="candle", once_at=1, atr="0.3"))),
                  intent=action("p0", action="modify", sl_policy="confirmed_trail_v1"))]
    if outcome in {"missed", "both_ready", "only_wider"}:
        from copy import deepcopy

        sibling = deepcopy(steps[0])
        sibling["id"] = "other"
        sibling["condition"]["managed_exit"]["candle"]["timeframe"] = "H4"
        if outcome != "missed":
            sibling["condition"]["managed_exit"]["protection"]["atr"] = "0.5"
        steps.append(sibling)
    with database.begin() as db:
        acct = service.account(db, account_id)
        from alerts import runtime_health
        from alerts.storage import Preference
        from alerts.trading.workflow_actions import require_capability

        role = db.get(Preference, runtime_health.key("trading_management"))
        role.value = {**role.value, "watermark": {"workflow": 8}}
        with pytest.raises(CapabilityError) as exc:
            require_capability(db, minimum=9)
        assert exc.value.code == "CLIENT_UPDATE_REQUIRED"
        role.value = {**role.value, "watermark": {"workflow": 9}}
        from datetime import UTC

        from alerts.trading import monthly
        monkeypatch.setattr(monthly, "zone", lambda account:UTC)
        initial, target = install(db, acct, [position("10", "0.30", tp="1.04000")], steps)
        revision = db.get(m.Revision, (target.plan_id, 1))
        revision.approved_at = bar["start"]
        step = schemas.PlanSpec.model_validate(revision.spec).steps[0]
        logical = db.scalar(select(m.Position.id))
        closed = True
        quote(acct, "1.10133" if outcome in {"frozen_transfer", "frozen_missed"} else "1.09800")
        management.tick(db, acct)
        if outcome == "missed":
            plan = db.get(m.Plan, target.plan_id)
            assert plan.state == "active"
            fact = db.get(m.ConditionState, (plan.id, 1, "guard")).evidence
            assert fact["consumed"] and not fact["confirmed"] and fact["status"]=="needs_review"
            assert fact["reason"]=="EXIT_WINDOW_MISSED"
            assert protection.settled_once(db, acct, step, logical)["state"] == "expired"
            view = service.plan_view(db,plan)
            assert [r["state"] for r in view["rules"] if r["step_id"]=="guard"] == ["expired"]
            assert sum(e["kind"]=="protection_missed" for e in view["timeline"]) == 1
            assert bridge.dispatch(db, acct, 1)["payload"]["sl"]=="1.10131"
            return
        if outcome in {"frozen_transfer", "frozen_missed"}:
            assert not db.scalar(select(m.Command))
            if outcome == "frozen_missed":
                from alerts.trading import domain
                plan = db.get(m.Plan, target.plan_id)
                pos = db.get(m.Position, logical)
                identity = domain.digest([step.rule_id, logical])
                for when in (end+1800000, end+1801000):
                    assert not protection.candidate(db,acct,plan,step,pos,acct.snapshot["orders"][0],RULE,identity,when)
                assert protection.settled_once(db,acct,step,logical)["state"]=="expired"
                assert len(list(db.scalars(select(m.Event).where(m.Event.kind=="protection_missed")))) == 1
                return
            order, = positions.list_positions(db, acct, schemas.PositionQuery(account_id=acct.id))["items"]
            other = transfer_spec(order)
            other["steps"] = [{**steps[0], "id":"alias", "intent":dict(steps[0]["intent"],position_step="p1")}]
            replacement = prepare(db,acct,other)
            service.apply_plan(db,acct,replacement)
            quote(acct,"1.09800")
            management.tick(db,acct)
            assert bridge.dispatch(db,acct,1)["payload"]["sl"] == "1.10131"
            assert len(list(db.scalars(select(m.Event).where(m.Event.kind=="protection_frozen")))) == 1
            return
        if outcome in {"distance", "distance_expired", "both_ready", "only_wider"}:
            from alerts.trading.commands import blocking

            queued = db.scalar(select(m.Command))
            quote(acct,"1.10133")
            assert not bridge.dispatch(db, acct, 1)
            assert queued.state == "accepted" and queued.generation is None
            assert queued.expires_at == min(end+1800000, revision.spec["expires_at"])
            assert queued.expires_at > now_ms()+30000
            assert not blocking(db, acct.id, include_waiting_entries=False)
            assert blocking(db, acct.id) == queued.id
            assert not bridge.dispatch(db, acct, 1)
            if outcome in {"both_ready", "only_wider"}:
                # H1 is locally too close; H4 can be registered. H1 may
                # become eligible again just before final dispatch.
                # Advance past the 5s recheck interval from the first pass.
                # Setup time since candle close varies on hosted runners.
                recheck = now_ms() + 5_000
                monkeypatch.setattr(management, "now_ms", lambda: recheck)
                management.tick(db,acct)
                assert len(list(db.scalars(select(m.Command))))==2
                if outcome == "both_ready":
                    quote(acct,"1.09800")
                write = bridge.dispatch(db,acct,1)
                assert write["payload"]["sl"] == ("1.10131" if outcome=="both_ready" else "1.10151")
                assert not bridge.dispatch(db,acct,1)
                term = MockTerminal(tmp_path/"race.db", initial)
                try:
                    receipt = term.execute(write)
                    assert receipt["state"] == "succeeded"
                    bridge.receipt(db, acct, 1, schemas.Receipt.model_validate(receipt))
                    assert not bridge.dispatch(db,acct,1)
                    assert len(list(db.scalars(select(m.Command).where(m.Command.state=="accepted"))))==1
                    snap = term.snapshot()
                    snap["sequence"] = acct.sequence+1
                    bridge.sync(db,acct,1,schemas.Snapshot.model_validate(snap))
                    quote(acct,"1.09800")
                    after = bridge.dispatch(db,acct,1)
                    if outcome=="both_ready":
                        assert not after
                        assert not list(db.scalars(select(m.Command).where(m.Command.state=="rejected")))
                        assert all(r["state"]=="completed" for r in service.plan_view(db,db.get(m.Plan,target.plan_id))["rules"])
                    else:
                        assert after and after["command_id"]==queued.id and after["payload"]["sl"]=="1.10131"
                        second = term.execute(after)
                        assert second["state"]=="succeeded"
                        assert second["evidence"]["order"]["tp"]=="1.04000"
                    assert not bridge.dispatch(db,acct,1)
                finally:
                    term.close()
                return
            if outcome == "distance_expired":
                monkeypatch.setattr(bridge,"now_ms",lambda: end+1800000)
                bridge.expire_commands(db,acct)
                assert queued.state=="expired" and queued.generation is None
                assert db.get(m.ConditionState, (target.plan_id,1,"guard")).evidence["status"]=="needs_review"
                assert protection.settled_once(db,acct,step,logical)["state"]=="expired"
                return
            quote(acct,"1.09800")
        if outcome == "expired":
            queued = db.scalar(select(m.Command))
            assert queued.generation is None
            queued.expires_at = now_ms() - 1
        cmd = bridge.dispatch(db, acct, 1)
        if outcome in {"rejected", "unknown"}:
            bridge.receipt(db, acct, 1, schemas.Receipt(command_id=cmd["command_id"], state=outcome,
                           evidence={"reason": "fixture"}))
        if outcome == "unknown":
            with pytest.raises(CapabilityError, match="尚未核实"):
                protection.settled_once(db, acct, step, logical)
            assert not bridge.dispatch(db, acct, 1)
            return
        if outcome in {"expired", "rejected"}:
            result = protection.settled_once(db, acct, step, logical)
            assert result["state"] == outcome
            order, = positions.list_positions(db, acct, schemas.PositionQuery(account_id=acct.id))["items"]
            other = transfer_spec(order)
            replacement = prepare(db, acct, other)
            service.apply_plan(db, acct, replacement)
            assert len(list(db.scalars(select(m.Command)))) == 1
            return
        if keep:
            assert cmd is None
        else:
            assert cmd and cmd["payload"]["sl"] == "1.10131"
            if outcome == "distance":
                assert cmd["command_id"] == queued.id
                assert cmd["expires_at"] <= now_ms()+30000
            with pytest.raises(CapabilityError, match="尚未核实"):
                protection.settled_once(db, acct, step, logical)
        assert not bridge.dispatch(db, acct, 1)

    if not keep:
        terminal = MockTerminal(tmp_path / "guard.db", initial)
        receipt = terminal.execute(cmd)
        with database.begin() as db:
            acct = service.account(db, account_id)
            bridge.receipt(db, acct, 1, schemas.Receipt.model_validate(receipt))
            with pytest.raises(CapabilityError, match="尚未核实"):
                protection.settled_once(db, acct, step, logical)
            if outcome == "delayed_snapshot":
                import time
                time.sleep(0.002)
                delayed = terminal.snapshot()
                delayed["sequence"] = acct.sequence + 1
                delayed["orders"][0]["sl"] = "1.10300"
                bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(delayed))
                with pytest.raises(CapabilityError, match="尚未核实"):
                    protection.settled_once(db, acct, step, logical)
            snap = terminal.snapshot()
            snap["sequence"] = acct.sequence + 1
            bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(snap))
        terminal.close()
    with database.begin() as db:
        acct = service.account(db, account_id)
        result = protection.settled_once(db, acct, step, logical)
        assert result["state"] == "completed" and bool(result["command_id"]) != keep
        assert acct.snapshot["orders"][0]["tp"] == "1.04000"
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
        view = service.plan_view(db, db.get(m.Plan,target.plan_id))
        assert view["rules"][0]["state"] == "completed"
        order, = positions.list_positions(db, acct, schemas.PositionQuery(account_id=acct.id))["items"]
        other = transfer_spec(order)
        other["steps"] = [{**steps[0], "id":"alias", "intent":dict(steps[0]["intent"],position_step="p1")}]
        next_plan = prepare(db, acct, other)
        service.apply_plan(db, acct, next_plan)
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
        assert len(list(db.scalars(select(m.Command)))) == (0 if keep else 1)
        assert db.get(m.ConditionState, (next_plan.plan_id,1,"alias")).evidence["consumed"]
