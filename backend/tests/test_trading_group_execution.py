"""Exercise T4–T6 against a durable isolated terminal and real worker paths."""
from copy import deepcopy
from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import bridge, management, plan_history, service
from alerts.trading import models as m
from alerts.trading import positions as position_service
from alerts.trading import schemas as s
from sqlalchemy import select
from test_trading_commands import account_id as demo_account
from test_trading_commands import snapshot
from test_trading_handoff import handoff, prepare
from test_trading_management import roundtrip
from test_trading_revisions import quote, spec, steps

from adapters.mt4.agent.mock import MockTerminal

account_id = demo_account


def group_spec(position, *, budget="20", sizing="fixed_lots_v1"):
    add, half = steps()[2:]
    half.pop("after")
    half["intent"]["position_step"] = "p1"
    add.update(trigger="p1", requires_break_even=True)
    add["condition"] = dict(kind="at_or_below",source="mt4_exit_v1",threshold="1.09610")
    add["intent"].update(price="1.09600", lots="0.05", sl="1.09800", max_loss_usd="15", sizing=sizing)
    return dict(spec(), schema_version=2, positions={"p1":position.id}, steps=[half,add],
                add_deadline=now_ms()+240000, max_adds=1, group_budget_usd=budget)


def arm(database, aid, terminal, **kwargs):
    _, target = handoff(database, aid, terminal)
    with database.begin() as db:
        acct = service.account(db, aid)
        pos = db.scalar(select(m.Position))
        quote(acct, "1.09700")
        q = prepare(db, acct, group_spec(pos, **kwargs), pid=target.plan_id, version=1)
        result = service.apply_plan(db, acct, q)
        assert result["state"] == "active"
        management.tick(db, acct)
        assert len(list(db.scalars(select(m.Command)))) == 2
        return q


def test_one_add_in_original_group(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    q = arm(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09610")
        management.tick(db, acct)
    frame,_ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["price"] == "1.09600"
    assert Decimal(frame["payload"]["lots"]) == Decimal("0.05")
    terminal.close()
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09610")
        management.tick(db, acct)
        positions = list(db.scalars(select(m.Position)))
        assert len(positions) == 2 and len({p.group_id for p in positions}) == 1
        added, = [p for p in positions if p.source_plan_id == q.plan_id]
        assert Decimal(added.anchor["sl"]) - Decimal(added.anchor["open_price"]) == Decimal(".002")
        group = db.get(m.TradingGroup, added.group_id)
        assert group.adds == 1
        assert len(list(db.scalars(select(m.Command)))) == 3
        assert not bridge.dispatch(db, acct, 1)


def test_budget_rounds_down_and_blocks_fixed():
    from alerts.trading.group_risk import size
    rule = dict(lot_step="0.01",lot_min="0.01",lot_max="10")
    assert size(rule, Decimal(8), Decimal(200), Decimal("0.05"), True) == Decimal("0.04")
    with pytest.raises(CapabilityError):
        size(rule, Decimal(8), Decimal(200), Decimal("0.05"), False)


@pytest.mark.parametrize("change", ["quote","sl","version","equity","limit","terminal"])
def test_recheck_before_sending_add(database, account_id, tmp_path, change):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    arm(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09610")
        management.tick(db, acct)
        cmd = db.scalar(select(m.Command).where(m.Command.step_id=="add"))
        assert cmd and cmd.state == "accepted"
        if change == "terminal":
            frame = bridge.dispatch(db,acct,1)
            bridge.receipt(db,acct,1,s.Receipt(command_id=cmd.id,state="rejected",
                evidence={"intent_hash":frame["intent_hash"],"reason":"ticket precondition changed"}))
        elif change == "quote":
            quote(acct, "1.09611")
        elif change == "sl":
            acct.snapshot["orders"][0]["sl"] = "1.10300"
        elif change == "version":
            acct.snapshot["instruments"][0]["version"] = "v2"
        elif change == "equity":
            acct.snapshot["equity_risk"]["paused"] = True
        else:
            db.scalar(select(m.TradingGroup)).adds = 1
        assert not bridge.dispatch(db, acct, 1)
        assert cmd.state == "rejected"
        if change in {"quote","terminal"}:
            from alerts.trading.handoff import release_review
            review = release_review(db,acct,s.PlanQuery(account_id=acct.id,plan_id=cmd.plan_id))
            assert review["items"][0]["ticket"] == acct.snapshot["orders"][0]["ticket"]
    terminal.close()


def test_reduction_suppresses_add_after_restart(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    q = arm(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct,"1.09400")
        management.tick(db,acct)
    frame,_ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["action"] == "close"
    terminal.close()
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct,"1.09400")
        management.tick(db,acct)
        assert not bridge.dispatch(db,acct,1)
        assert db.get(m.ConditionState,(q.plan_id,2,"add")).evidence["reason"] == "REDUCTION_PRIORITY"
        assert db.scalar(select(m.TradingGroup)).adds == 0


def group_exit_spec(pos):
    body = group_spec(pos)
    close = steps()[3]
    close.pop("after")
    close.update(id="flat",trigger="p1",targets=["p1","add"])
    close["condition"]["threshold"]="3"
    close["intent"].pop("original_fraction")
    close["intent"].update(position_step="p1",close_remaining=True)
    body["steps"].append(close)
    return body


class StatementTerminal(MockTerminal):
    """Supply statement timestamps, execution prices and per-close fees to archive capture."""

    @staticmethod
    def facts(order):
        order["open_time"]="2026.12.15 12:00:00"
        if order["status"]=="closed":
            order["close_time"]="2026.12.15 16:00:00"
            order["close_price"]=order.get("close_price") or "1.09100"
            order["profit"]=str((Decimal(order["open_price"])-Decimal(order["close_price"]))*Decimal(order["lots"])*100000)
            order["commission"]="-1"

    def snapshot(self):
        snap=super().snapshot()
        for index,order in enumerate(snap["history"]):
            order["close_price"]=self.prices[index]
        for order in snap["orders"]+snap["history"]:
            self.facts(order)
        return snap

    def execute(self,frame):
        receipt=super().execute(frame)
        if frame["payload"]["action"]=="close":
            self.prices.append(self.ask)
            receipt["evidence"]["order"]["close_price"]=self.ask
        for key in ("order","remaining_order"):
            if key in receipt["evidence"]:
                self.facts(receipt["evidence"][key])
        return receipt


@pytest.mark.parametrize("gap", [False,True])
def test_group_flat_with_future_member_and_restart(database, account_id, tmp_path, gap):
    terminal = StatementTerminal(tmp_path / "demo.db", snapshot().model_dump())
    terminal.prices=[]
    _, target = handoff(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db,account_id)
        quote(acct,"1.09700")
        pos = db.scalar(select(m.Position))
        batch=group_exit_spec(pos)
        if gap:
            single=deepcopy(batch["steps"][-1])
            single.pop("targets")
            single.pop("trigger")
            single.update(id="a-single",priority=0)
            batch["steps"].append(single)
        q = prepare(db,acct,batch,pid=target.plan_id,version=1)
        service.apply_plan(db,acct,q)
    def tick(ask):
        terminal.ask=ask
        with database.begin() as db:
            acct = service.account(db,account_id)
            quote(acct,ask)
            management.tick(db,acct)
    tick("1.09610")
    roundtrip(database,account_id,terminal)
    if not gap:
        tick("1.09400")
        frame,_=roundtrip(database,account_id,terminal)
        assert Decimal(frame["payload"]["lots"]) == Decimal("0.05")
    tick("1.09100")
    roundtrip(database,account_id,terminal)
    prices=terminal.prices
    terminal.close()
    terminal = StatementTerminal(tmp_path / "demo.db", snapshot().model_dump())
    terminal.prices=prices
    tick("1.09900" if gap else "1.09100")
    roundtrip(database,account_id,terminal)
    tick("1.09100")
    assert not terminal.snapshot()["orders"]
    with database.begin() as db:
        assert db.get(m.Plan,q.plan_id).state == "completed"
        cmds=list(db.scalars(select(m.Command)))
        assert [c.payload["action"] for c in cmds].count("open")==2
        assert [c.payload["action"] for c in cmds].count("close")== (2 if gap else 3)
        assert all(p.status=="closed" for p in db.scalars(select(m.Position)))
        assert not db.scalar(select(m.Assignment).where(m.Assignment.ended_at.is_(None)))
        if not gap:
            acct=service.account(db,account_id)
            group=db.scalar(select(m.TradingGroup))
            by_group=position_service.get_group(db,acct,s.GroupQuery(account_id=account_id,group_id=group.id))
            history=plan_history.history(db,acct,s.PlanHistoryQuery(account_id=account_id))
            assert by_group["quantity_complete"]
            assert history["coverage"]["plans_with_linked_orders"]==2
            replay=next(item for item in history["items"] if item["plan_id"]==q.plan_id)
            assert len(replay["orders"])==3 and len(replay["positions"])==2
            assert {row["position_id"] for row in replay["orders"]}=={p["position_id"] for p in replay["positions"]}
            original=next(p for p in replay["positions"] if p["source_plan_id"]!=q.plan_id)
            assert Decimal(original["protections"][0]["sl"])==Decimal(original["entry"])
            assert len({g["plan_id"] for g in original["assignments"]})==2
            for totals in (by_group,history):
                assert totals["realized_count"]==3 and totals["net_complete"]
                assert Decimal(totals["net"])==Decimal("97")
    terminal.close()


def test_group_second_rejection_is_not_replayed(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    _, target = handoff(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db,account_id)
        quote(acct,"1.09700")
        pos = db.scalar(select(m.Position))
        q = prepare(db,acct,group_exit_spec(pos),pid=target.plan_id,version=1)
        service.apply_plan(db,acct,q)
        quote(acct,"1.09610")
        management.tick(db,acct)
    roundtrip(database,account_id,terminal)
    with database.begin() as db:
        acct = service.account(db,account_id)
        quote(acct,"1.09100")
        management.tick(db,acct)
    roundtrip(database,account_id,terminal)
    with database.begin() as db:
        acct = service.account(db,account_id)
        management.tick(db,acct)
        frame=bridge.dispatch(db,acct,1)
        bridge.receipt(db,acct,1,s.Receipt(command_id=frame["command_id"],state="rejected",evidence={"reason":"synthetic"}))
    with database.begin() as db:
        acct = service.account(db,account_id)
        management.tick(db,acct)
        assert db.get(m.Plan,q.plan_id).state=="stopped"
        progress=db.get(m.ConditionState,(q.plan_id,q.version,"flat")).evidence
        assert [t["state"] for t in progress["targets"]]==["succeeded","rejected"]
        assert len(list(db.scalars(select(m.Command))))==5
        assert not bridge.dispatch(db,acct,1)
        with pytest.raises(CapabilityError) as error:
            service.control_plan(db,acct,s.ControlPlan(account_id=account_id,plan_id=q.plan_id,
                version=q.version,control="activate",idempotency_key="retry"))
        assert error.value.code=="GROUP_EXIT_INCOMPLETE"
        member=db.scalar(select(m.Position).where(m.Position.status=="open"))
        grant=db.scalar(select(m.Assignment).where(m.Assignment.position_id==member.id,m.Assignment.ended_at.is_(None)))
        action=steps()[1]
        action.pop("after")
        action["intent"]["position_step"]="left"
        replacement=dict(spec(),schema_version=2,positions={"left":member.id},
            takeover={"left":dict(plan_id=q.plan_id,version=q.version,generation=grant.generation)},steps=[action])
        next_plan=prepare(db,acct,replacement)
        check=service.preview(db,acct,db.get(m.Plan,next_plan.plan_id))
        assert any(r["state"]=="interrupted" for r in check["holdings"]["left"]["prior"])
        service.apply_plan(db,acct,next_plan)
        assert db.get(m.Plan,q.plan_id).state=="transferred"
        assert len(list(db.scalars(select(m.Command))))==5
    terminal.close()


def test_repair_above_risk_limit_only_for_strict_tightening(database,account_id):
    from alerts.trading.domain import check_intent, order_hash
    from test_trading_handoff import external_order
    with database.begin() as db:
        acct=service.account(db,account_id)
        order=external_order("70")
        acct.snapshot={**acct.snapshot,"orders":[order,external_order("71")]}
        payload=dict(action="modify",ticket=order["ticket"],expected_order_hash=order_hash(order),
            symbol="EURUSD",rule_version="v1",sl="1.10200",max_loss_usd="10",max_deviation="0.0002",max_spread="0.0003")
        check_intent(acct,payload,now_ms(),risk_limit="15")
        for stop in ["1.10300","1.10400","0"]:
            with pytest.raises(CapabilityError):
                check_intent(acct,dict(payload,sl=stop),now_ms(),risk_limit="15")


def test_shared_exit_requires_whole_group_for_transfer(database, account_id, tmp_path):
    from test_trading_handoff import transfer_spec
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    _, target = handoff(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db,account_id)
        quote(acct,"1.09700")
        pos = db.scalar(select(m.Position))
        q = prepare(db,acct,group_exit_spec(pos),pid=target.plan_id,version=1)
        service.apply_plan(db,acct,q)
        quote(acct,"1.09610")
        management.tick(db,acct)
    roundtrip(database,account_id,terminal)
    with database.begin() as db:
        acct=service.account(db,account_id)
        members=position_service.list_positions(db,acct,s.PositionQuery(account_id=account_id))["items"]
        first, second = sorted(members,key=lambda p:Decimal(p["original_lots"]),reverse=True)
        partial = transfer_spec(first)
        created=service.save_plan(db,acct,s.SavePlan(account_id=account_id,expected_version=0,
            spec=partial,idempotency_key="partial"))
        preview=service.preview(db,acct,db.get(m.Plan,created["id"]))
        assert "SHARED_DEPENDENCY" in preview["issues"]
        both=transfer_spec(first)
        both["positions"]["p2"]=second["position_id"]
        both["takeover"]["p2"]=transfer_spec(second)["takeover"]["p1"]
        guard=steps()[1]
        guard.pop("after")
        guard["intent"]["position_step"]="p2"
        both["steps"].append(guard)
        new=prepare(db,acct,both)
        result=service.apply_plan(db,acct,new)
        assert len(result["broker_review"]["orders"])==2
        assert db.get(m.Plan,target.plan_id).state=="transferred"
        assert db.scalar(select(m.TradingGroup)).adds==1
        assert len(list(db.scalars(select(m.Command))))==3
    terminal.close()


def test_fractional_group_restart_preserves_both_remainders(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    _, target = handoff(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db,account_id)
        quote(acct,"1.09700")
        pos = db.scalar(select(m.Position))
        body = group_exit_spec(pos)
        body["steps"].pop(0)
        action = body["steps"][-1]["intent"]
        action.pop("close_remaining")
        action["original_fraction"]="0.5"
        q = prepare(db,acct,body,pid=target.plan_id,version=1)
        service.apply_plan(db,acct,q)
        quote(acct,"1.09610")
        management.tick(db,acct)
    roundtrip(database,account_id,terminal)
    for ask in ("1.09100","1.09900"):
        with database.begin() as db:
            acct = service.account(db,account_id)
            quote(acct,ask)
            management.tick(db,acct)
        roundtrip(database,account_id,terminal)
        terminal.close()
        terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    with database.begin() as db:
        acct = service.account(db,account_id)
        quote(acct,"1.09100")
        management.tick(db,acct)
        management.tick(db,acct)
        assert not bridge.dispatch(db,acct,1)
        assert db.get(m.Plan,q.plan_id).state=="active"
        progress=db.get(m.ConditionState,(q.plan_id,q.version,"flat")).evidence
        assert progress["confirmed"] and all(i["confirmed"] for i in progress["targets"])
        assert sorted(Decimal(i["close_lots"]) for i in progress["targets"])==[Decimal(".02"),Decimal(".05")]
        assert sorted(Decimal(p.remaining_lots) for p in db.scalars(select(m.Position)))==[Decimal(".03"),Decimal(".05")]
        assert len(list(db.scalars(select(m.Command))))==5
        from test_trading_handoff import transfer_spec
        members=position_service.list_positions(db,acct,s.PositionQuery(account_id=account_id))["items"]
        src,added=sorted(members,key=lambda p:Decimal(p["original_lots"]),reverse=True)
        action=body["steps"][-1]
        action.update(trigger="new",targets=["extra","new"])
        action["intent"]["position_step"]="new"
        renamed=dict(spec(),schema_version=2,positions={"new":src["position_id"],"extra":added["position_id"]},
            takeover={alias:transfer_spec(item)["takeover"]["p1"] for alias,item in [("new",src),("extra",added)]},
            steps=[action])
        draft=service.save_plan(db,acct,s.SavePlan(account_id=acct.id,expected_version=0,
            spec=renamed,idempotency_key="rename"))
        preview=service.preview(db,acct,db.get(m.Plan,draft["id"]))
        assert "RULE_CONSUMED" in preview["issues"],preview
    terminal.close()


def test_unchanged_shared_exit_is_not_reported_as_removed(database,account_id,tmp_path):
    terminal=MockTerminal(tmp_path/"demo.db",snapshot().model_dump())
    _,target=handoff(database,account_id,terminal)
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09700")
        body=group_exit_spec(db.scalar(select(m.Position)))
        request=prepare(db,acct,body,pid=target.plan_id,version=1)
        result=service.apply_plan(db,acct,request)
        draft=service.save_plan(db,acct,s.SavePlan(account_id=account_id,plan_id=target.plan_id,
            expected_version=2,spec=dict(result["spec"],title="Updated title"),idempotency_key="rename"))
        preview=service.preview(db,acct,db.get(m.Plan,draft["id"]))
        assert not preview["issues"]
        prior=preview["holdings"]["p1"]["prior"]
        assert [p["state"] for p in prior if p["group_exit"]]==["kept"]
    terminal.close()


def test_three_members_stop_after_rejection_and_changed_remainder(database, account_id, tmp_path):
    from test_trading_handoff import external_order, external_spec

    orders = [dict(external_order(str(n)), commission="0", swap="0", profit="0") for n in (10, 11, 12)]
    terminal = MockTerminal(tmp_path / "three.db", dict(snapshot().model_dump(), orders=orders))
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "orders": orders}
        adoption = prepare(db, acct, dict(external_spec(orders), group_external=True))
        service.apply_plan(db, acct, adoption)
        members = {f"p{i}": p.id for i, p in enumerate(db.scalars(select(m.Position).order_by(m.Position.id)))}
        flat = group_exit_spec(db.scalar(select(m.Position)))["steps"][-1]
        flat.update(trigger="p0", targets=list(members))
        flat["intent"]["position_step"] = "p0"
        body = dict(spec(), schema_version=2, positions=members, steps=[flat])
        q = prepare(db, acct, body, pid=adoption.plan_id, version=1)
        service.apply_plan(db, acct, q)
        quote(acct, "1.09100")
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    terminal.close()
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        bridge.receipt(db, acct, 1, s.Receipt(command_id=frame["command_id"], state="rejected",
                                            evidence={"reason": "synthetic"}))
    for _ in range(2):
        with database.begin() as db:
            acct = service.account(db, account_id)
            progress = db.get(m.ConditionState, (q.plan_id, q.version, "flat"))
            third = progress.evidence["targets"][2]["ticket"]
            acct.snapshot = {**acct.snapshot, "orders": [
                dict(o, lots="0.05") if o["ticket"] == third else o for o in acct.snapshot["orders"]]}
            management.tick(db, acct)
            assert db.get(m.Plan, q.plan_id).state == "stopped"
            first, second, last = progress.evidence["targets"]
            assert first["confirmed"] and first["state"] == "succeeded"
            assert second["state"] == "rejected" and not last.get("command_id")
            assert len(list(db.scalars(select(m.Command)))) == 2
            assert not bridge.dispatch(db, acct, 1)


def test_execution_switch_never_revives_a_queued_add(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "switch.db", snapshot().model_dump())
    q = arm(database, account_id, terminal)
    terminal.close()
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09610")
        management.tick(db, acct)
        add, = db.scalars(select(m.Command).where(m.Command.step_id == "add"))
        assert add.state == "accepted"
        service.set_execution(db, acct, s.ExecutionSwitch(account_id=account_id, environment="demo",
                                                        enabled=False, idempotency_key="off"))
        assert add.state == "rejected" and db.get(m.Plan, q.plan_id).state == "stopped"
    with database.begin() as db:
        acct = service.account(db, account_id)
        service.set_execution(db, acct, s.ExecutionSwitch(account_id=account_id, environment="demo",
                                                        enabled=True, idempotency_key="on"))
        quote(acct, "1.09610")
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
        assert db.get(m.Plan, q.plan_id).state == "stopped"
        assert len(list(db.scalars(select(m.Command)))) == 3
        assert Decimal(acct.snapshot["orders"][0]["sl"]) == Decimal("1.10000")


def test_excess_risk_on_actual_add_receipt_freezes_execution(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "overrun.db", snapshot().model_dump())
    arm(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09610")
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        receipt = terminal.execute(frame)
        receipt["evidence"]["order"]["open_price"] = "1.09000"
        bridge.receipt(db, acct, 1, s.Receipt(**receipt))
    terminal.close()
    with database.begin() as db:
        acct = service.account(db, account_id)
        cmd = db.get(m.Command, frame["command_id"])
        assert cmd.state == "unknown" and "filled_risk_outside_approved_limit" in cmd.result["protection_violations"]
        assert "RESULT_UNKNOWN" in service.state(db, acct)["blockers"]
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
        assert len(list(db.scalars(select(m.Command)))) == 3

def test_tiny_add_budget_preserves_exit(database,account_id,tmp_path):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    q=arm(database,account_id,terminal,sizing="risk_budget_usd_v1")
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09610")
        # An adverse tick-value change makes the approved cap insufficient for even one lot step.
        acct.snapshot["instruments"][0]["tick_value"]="100"
        management.tick(db,acct)
        assert db.get(m.Plan,q.plan_id).state=="active"
        assert not bridge.dispatch(db,acct,1)
        acct.snapshot["instruments"][0]["tick_value"]="1"
        quote(acct,"1.09400")
        management.tick(db,acct)
        assert bridge.dispatch(db,acct,1)["payload"]["action"]=="close"
    terminal.close()


def test_group_half_reserves_quantity(database,account_id,tmp_path):
    terminal=MockTerminal(tmp_path/"demo.db",snapshot().model_dump())
    _,target=handoff(database,account_id,terminal)
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09700")
        body=group_exit_spec(db.scalar(select(m.Position)))
        single,_,group=body["steps"]
        single["intent"].pop("original_fraction")
        single["intent"]["lots"]="0.07"
        group["intent"].pop("close_remaining")
        group["intent"]["original_fraction"]="0.7"
        draft=service.save_plan(db,acct,s.SavePlan(account_id=acct.id,plan_id=target.plan_id,
            expected_version=1,idempotency_key="overdraw",spec=body))
        review=service.preview(db,acct,db.get(m.Plan,draft["id"]))
        assert "SHARE_UNEXECUTABLE" in review["issues"]
    terminal.close()


def test_actual_add_revalues_older_members(database,account_id,tmp_path):
    terminal=MockTerminal(tmp_path/"demo.db",snapshot().model_dump())
    from test_trading_revisions import open_once
    original=open_once(database,account_id,terminal)
    with database.begin() as db:
        acct=service.account(db,account_id)
        service.apply_plan(db,acct,original)
        body=group_spec(db.scalar(select(m.Position)),budget="41")
        body["steps"][1]["requires_break_even"]=False
        request=prepare(db,acct,body,pid=original.plan_id,version=2)
        service.apply_plan(db,acct,request)
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09610")
        management.tick(db,acct)
        frame=bridge.dispatch(db,acct,1)
        receipt=terminal.execute(frame)
        # USD exposure rises from 30+10 to 30.9+10.3. The new fill alone is within 11.
        acct.snapshot["instruments"][0]["tick_value"]="1.03"
        bridge.receipt(db,acct,1,s.Receipt(**receipt))
        cmd=db.get(m.Command,frame["command_id"])
        assert cmd.state=="unknown"
        assert "filled_group_risk_outside_approved_limit" in cmd.result["protection_violations"]
        assert "filled_risk_outside_approved_limit" not in cmd.result["protection_violations"]
    terminal.close()


def test_group_partial_does_not_consume_future_add(database,account_id,tmp_path):
    terminal=MockTerminal(tmp_path/"demo.db",snapshot().model_dump())
    _,target=handoff(database,account_id,terminal)
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09700")
        body=group_exit_spec(db.scalar(select(m.Position)))
        body["steps"].pop(0)
        group=body["steps"][-1]
        group["intent"].pop("close_remaining")
        group["intent"]["original_fraction"]="0.5"
        group["condition"]["threshold"]="1.1"
        q=prepare(db,acct,body,pid=target.plan_id,version=1)
        service.apply_plan(db,acct,q)
        quote(acct,"1.09650")
        management.tick(db,acct)
    frame,_=roundtrip(database,account_id,terminal)
    assert frame["payload"]["action"]=="close"
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09610")
        management.tick(db,acct)
        assert bridge.dispatch(db,acct,1)["payload"]["action"]=="open"
    terminal.close()


def test_group_partial_waits_for_tighter_protection(database,account_id,tmp_path):
    terminal=MockTerminal(tmp_path/"demo.db",snapshot().model_dump())
    _,target=handoff(database,account_id,terminal)
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09700")
        body=group_exit_spec(db.scalar(select(m.Position)))
        guard=steps()[1]
        guard.pop("after")
        guard["intent"].pop("sl_policy")
        guard["intent"].update(sl="1.09900",position_step="p1")
        guard["condition"]["threshold"]="2"
        body["steps"][0]=guard
        group=body["steps"][-1]
        group["intent"].pop("close_remaining")
        group["intent"]["original_fraction"]="0.5"
        q=prepare(db,acct,body,pid=target.plan_id,version=1)
        service.apply_plan(db,acct,q)
        quote(acct,"1.09100")
        management.tick(db,acct)
    frame,_=roundtrip(database,account_id,terminal)
    assert frame["payload"]["action"]=="modify"
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09100")
        management.tick(db,acct)
        assert bridge.dispatch(db,acct,1)["payload"]["action"]=="close"
        run=db.scalar(select(m.RuleRun).where(m.RuleRun.command_id.is_(None)))
        assert run.evidence["reason"]=="REDUCTION_PRIORITY"
    terminal.close()


@pytest.mark.parametrize("delta", [-1, 0, 1])
@pytest.mark.parametrize("boundary", ["add_deadline", "expires_at"])
def test_workflow_holding_deadlines(database, account_id, tmp_path, monkeypatch, delta, boundary):
    from types import SimpleNamespace

    from alerts import storage

    terminal = MockTerminal(tmp_path / "boundary.db", snapshot().model_dump())
    try:
        q = arm(database, account_id, terminal)
        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = db.get(m.Plan, q.plan_id)
            approved = db.get(m.Revision, (plan.id, plan.approved_version))
            at = approved.spec[boundary] + delta
            monkeypatch.setattr(storage, "datetime", SimpleNamespace(
                now=lambda tz: SimpleNamespace(timestamp=lambda: (at+0.1)/1000)))
            assert now_ms() == at
            acct.observed_at = at
            quote(acct, "1.09610")
            acct.snapshot["captured_at"] = at
            from alerts import runtime_health as health

            for role in health.TRADING_ROLES:
                heartbeat = db.get(storage.Preference, health.key(role))
                heartbeat.value = dict(heartbeat.value, checked_at=at, last_success_at=at)
            db.flush()
            management.tick(db, acct)
            db.flush()
            commands = list(db.scalars(select(m.Command)))
            assert len(commands) == (3 if boundary == "add_deadline" and delta < 0 else 2)
            assert (plan.state == "expired") == (boundary == "expires_at" and delta >= 0)
            assert db.scalar(select(m.Position)).status == "open"
    finally:
        terminal.close()
