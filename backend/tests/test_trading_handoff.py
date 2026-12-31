"""Account-scoped, transactional ownership, preserving original fill facts."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import entry_preparation, management, positions, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.domain import order_hash
from sqlalchemy import select
from test_trading_commands import account_id as demo_account
from test_trading_commands import approved, intent, snapshot
from test_trading_management import roundtrip
from test_trading_revisions import open_once, quote, spec, steps

from adapters.mt4.agent.mock import MockTerminal

account_id = demo_account


def prepare(db, acct, rules, *, pid=None, version=0):
    draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, plan_id=pid, expected_version=version,
        idempotency_key="prepare", spec=rules))
    plan = db.get(m.Plan, draft["id"])
    check = service.preview(db, acct, plan)
    assert not check["issues"], check
    return s.ApplyPlan(account_id=acct.id, plan_id=plan.id, version=plan.version,
        approved_version=plan.approved_version or 0, digest=draft["digest"],
        review_digest=check["review_digest"], idempotency_key="accept-"+plan.id)


def transfer_spec(item):
    half = steps()[3]
    half.pop("after")
    half["intent"]["position_step"] = "p1"
    return dict(spec(), schema_version=2, positions={"p1": item["position_id"]},
                takeover={"p1":dict(plan_id=item["manager_plan_id"], version=item["managed_version"],
                                    generation=item["generation"])}, steps=[half])


def handoff(database, aid, terminal):
    first = open_once(database, aid, terminal)
    with database.begin() as db:
        acct = service.account(db, aid)
        service.apply_plan(db, acct, first)
        quote(acct, "1.09700")
        management.tick(db, acct)
    roundtrip(database, aid, terminal)
    with database.begin() as db:
        acct = service.account(db, aid)
        item, = positions.list_positions(db, acct, s.PositionQuery(account_id=aid))["items"]
        assert Decimal(item["original_r"]) == Decimal("0.003")
        rules = transfer_spec(item)
        target = prepare(db, acct, rules)
        rival = prepare(db, acct, rules)
        assert db.get(m.Plan, first.plan_id).state == "active"
        result = service.idempotent(db, acct, target, service.apply_plan)
        assert result == service.idempotent(db, acct, target, service.apply_plan)
        assert result["state"] == "active"
        assert [o["ticket"] for o in result["broker_review"]["orders"]] == [item["ticket"]]
        assert result["broker_review"]["next_steps"] == ["half"]
        source, = result["managed_positions"]
        assert source["source_plan_id"] == first.plan_id and source["ticket"] == item["ticket"]
        assert Decimal(source["initial_sl"]) == Decimal("1.10300")
        assert db.get(m.Plan, first.plan_id).state == "transferred"
        from alerts.trading import workflow
        previous = workflow.read(db, acct, first.plan_id)[0]["workflow"]
        assert previous["group"] == "ended" and previous["transfer_targets"] == [target.plan_id]
        with pytest.raises(CapabilityError):
            service.apply_plan(db, acct, rival)
        with pytest.raises(CapabilityError):
            service.control_plan(db, acct, s.ControlPlan(account_id=aid, plan_id=first.plan_id,
                idempotency_key="restore", control="activate", version=2))
        assert len(list(db.scalars(select(m.Command)))) == 2
        owner, = db.scalars(select(m.Assignment).where(m.Assignment.ended_at.is_(None)))
        assert (owner.plan_id, owner.generation) == (target.plan_id, 3)
        return first, target


def test_handoff_then_partial_exit(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    first, target = handoff(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09400")
        management.tick(db, acct)
    frame, _ = roundtrip(database, account_id, terminal)
    assert Decimal(frame["payload"]["lots"]) == Decimal("0.05")
    with database.begin() as db:
        cmd = db.scalar(select(m.Command).where(m.Command.step_id == "half"))
        assert cmd.plan_id == target.plan_id
        assert db.scalar(select(m.Position)).source_plan_id == first.plan_id
        archived = service.control_plan(db, service.account(db, account_id),
            s.ControlPlan(account_id=account_id, plan_id=first.plan_id, version=2,
                          control="archive", idempotency_key="archive-after-transfer"))
        assert archived["state"] == "archived"
    terminal.close()


def test_unbound_management_requires_holdings_before_apply(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        order = external_order("10")
        definition = dict(symbol=order["symbol"], side=order["order_type"], hours=24,
                          rules=[dict(unit="r", value="2", action="part", percent="50")])
        unbound = dict(spec(), schema_version=2, management_rules=definition, steps=[])
        draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="unbound", spec=unbound))
        plan = db.get(m.Plan, draft["id"])
        assert draft["state"] == "draft" and draft["approved_version"] is None
        check = service.preview(db, acct, plan)
        assert check["issues"] == ["HOLDINGS_REQUIRED"] and "review_digest" not in check
        assert entry_preparation.review(db, acct, plan)["issues"] == ["NOT_ENTRY_DRAFT"]
        with pytest.raises(CapabilityError, match="独立挂单"):
            entry_preparation.approve(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=plan.id,
                version=1, digest=draft["digest"], idempotency_key="unbound-entry"))
        with pytest.raises(CapabilityError, match="HOLDINGS_REQUIRED"):
            service.apply_plan(db, acct, s.ApplyPlan(account_id=acct.id, plan_id=plan.id,
                version=1, approved_version=0, digest=draft["digest"], review_digest=draft["digest"],
                confirm_entry=True, idempotency_key="unbound-apply"))
        assert not list(db.scalars(select(m.Assignment)))
        assert not list(db.scalars(select(m.Command)))

        acct.snapshot = {**acct.snapshot, "orders": [order]}
        body = dict(external_spec([order]), management_rules=definition)
        half = steps()[3]
        half.pop("after")
        half["intent"]["position_step"] = "p0"
        body["steps"] = [half]
        q = prepare(db, acct, body, pid=plan.id, version=1)
        applied = service.apply_plan(db, acct, q)
        assert applied["id"] == draft["id"] and applied["approved_version"] == 2
        assert applied["state"] == "active"
        assert len(list(db.scalars(select(m.Assignment)))) == 1
        assert not list(db.scalars(select(m.Command)))


def test_atomic_external_batch(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        orders = [external_order(str(n)) for n in (10, 11)]
        acct.snapshot = {**acct.snapshot, "orders":orders}
        body = external_spec(orders)
        q = prepare(db, acct, body)
        changed = deepcopy(acct.snapshot)
        changed["orders"][1]["sl"] = "1.10500"
        acct.snapshot = changed
        with pytest.raises(CapabilityError):
            service.apply_plan(db, acct, q)
        assert not db.scalar(select(m.Assignment))
        acct.snapshot = {**acct.snapshot, "orders":orders}
        service.apply_plan(db, acct, q)
        assert len(list(db.scalars(select(m.Assignment)))) == 2
        assert not db.scalar(select(m.Command))


@pytest.mark.parametrize("saved_management", [False, True])
def test_remainder_transfer_cannot_repeat_consumed_exit(database, account_id, tmp_path, saved_management):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    first, second = handoff(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09400")
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        item, = positions.list_positions(db, acct, s.PositionQuery(account_id=account_id))["items"]
        assert Decimal(item["remaining_lots"]) == Decimal("0.05")
        assert item["ticket"] != item["tickets"][0]["ticket"]
        quote(acct, "1.09400")
        rules = transfer_spec(item)
        rules["steps"][0]["id"] = "renamed"
        if saved_management:
            rules["management_rules"] = dict(symbol="EURUSD", side="sell", hours=24,
                rules=[dict(unit="r", value="2", action="part", percent="50")])
            rules["steps"][0]["intent"]["max_spread"] = "0.00035"
        q = prepare(db, acct, rules)
        result = service.apply_plan(db, acct, q)
        assert result["rules"][0]["state"] == "completed"
        ids = []
        for change in (first, second, q):
            rev = db.get(m.Revision, (change.plan_id, change.version))
            ids.append(next(st["rule_id"] for st in rev.spec["steps"] if st["module"] == "exit"))
        assert len(set(ids)) == 1
        management.tick(db, acct)
        assert len(list(db.scalars(select(m.Command)))) == 3
        assert db.get(m.Plan, second.plan_id).state == "transferred"
    terminal.close()


def external_order(ticket):
    return dict(ticket=ticket, symbol="EURUSD", order_type="sell", lots="0.10",
                status="position", open_price="1.10000", sl="1.10300", tp="0",
                broker_time="2026.12.15 10:00:00")


def external_spec(orders):
    external, guards = {}, []
    for i, order in enumerate(orders):
        alias = f"p{i}"
        external[alias] = dict(lots_basis="adoption", risk_basis="adoption", ticket=order["ticket"], symbol=order["symbol"], expected_order_hash=order_hash(order))
        guard = steps()[1]
        guard.pop("after")
        guard["id"] = "guard"+alias
        guard["intent"]["position_step"] = alias
        guards.append(guard)
    return dict(spec(), schema_version=2, external=external, steps=guards)


def test_add_external_then_transfer_first_only(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        orders = [external_order(str(n)) for n in (10, 11)]
        acct.snapshot = {**acct.snapshot, "orders":orders}
        query = s.PositionQuery(account_id=account_id, available=True)
        assert positions.list_positions(db, acct, query)["total"] == 2
        first = prepare(db, acct, external_spec(orders[:1]))
        service.apply_plan(db, acct, first)
        assert positions.list_positions(db, acct, query)["total"] == 1
        both = external_spec(orders)
        del both["external"]["p0"]
        original = db.scalar(select(m.Position))
        both["positions"] = {"p0":original.id}
        second = prepare(db, acct, both, pid=first.plan_id, version=1)
        service.apply_plan(db, acct, second)
        assert not positions.list_positions(db, acct, query)["items"]
        items = positions.list_positions(db, acct, s.PositionQuery(account_id=account_id))["items"]
        from alerts.trading.workflow_actions import record
        gate = record(db, db.get(m.Plan, first.plan_id))
        seq = gate.sequence
        third = prepare(db, acct, transfer_spec(next(i for i in items if i["ticket"] == "10")))
        from alerts.trading import handoff
        release = handoff.release_review(db, acct, first)
        record(db, db.get(m.Plan, first.plan_id), add="stop_add")
        assert handoff.release_review(db, acct, first)["review_digest"] != release["review_digest"]
        with pytest.raises(CapabilityError) as stale:
            service.apply_plan(db, acct, third)
        assert stale.value.code == "REVIEW_CHANGED"
        assert db.query(m.Assignment).filter_by(plan_id=first.plan_id, ended_at=None).count() == 2
        check = service.preview(db, acct, db.get(m.Plan, third.plan_id))
        third = third.model_copy(update={"review_digest": check["review_digest"]})
        service.apply_plan(db, acct, third)
        assert gate.sequence == seq + 2
        assert db.get(m.Plan, first.plan_id).state == "active"
        quote(acct, "1.09700")
        management.tick(db, acct)
        cmd, = db.scalars(select(m.Command))
        assert cmd.plan_id == first.plan_id and cmd.payload["ticket"] == "11"


@pytest.mark.parametrize("change,code", [
    ({"order_type":"buy", "sl":"1.09"}, "INCOMPATIBLE_POSITION"),
    ({"symbol":"XAUUSD"}, "INCOMPATIBLE_POSITION"),
    ({"sl":"0"}, "STOP_REQUIRED"),
    ({"status":"pending"}, "POSITION_CHANGED"),
])
def test_external_reasons(database, account_id, change, code):
    with database.begin() as db:
        acct = service.account(db, account_id)
        orders = [external_order("10"), dict(external_order("11"), **change)]
        acct.snapshot = {**acct.snapshot, "orders":orders}
        body = external_spec(orders)
        body["steps"][1]["intent"]["symbol"] = orders[1]["symbol"]
        draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="mixed", spec=body))
        review = service.preview(db, acct, db.get(m.Plan, draft["id"]))
        assert review["holdings"]["p1"]["issue"] == code
        assert "review_digest" not in review
        assert not db.scalar(select(m.Assignment))


@pytest.mark.parametrize("basis,stop,reason", [
    ("specified", "1.10400", None),
    ("specified", "1.09900", "ORIGINAL_R_UNKNOWN"),
    ("unknown", None, None),
    ("adoption", None, "ORIGINAL_R_UNKNOWN"),
])
def test_adoption_basis_is_not_a_broker_edit(database, account_id, basis, stop, reason):
    with database.begin() as db:
        acct = service.account(db, account_id)
        order = dict(external_order("10"), sl="1.10000")
        acct.snapshot = {**acct.snapshot, "orders":[order]}
        body = external_spec([order])
        body["external"]["p0"].update(risk_basis=basis, original_sl=stop)
        if basis == "unknown":
            body["steps"][0]["condition"] = dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.09600")
        if reason:
            draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
                idempotency_key="bad-risk", spec=body))
            review = service.preview(db, acct, db.get(m.Plan, draft["id"]))
            assert reason in review["issues"]
            return
        q = prepare(db, acct, body)
        service.apply_plan(db, acct, q)
        item, = positions.list_positions(db, acct, s.PositionQuery(account_id=account_id))["items"]
        assert item["risk_basis"] == basis and item["initial_sl"] == stop
        assert item["original_r"] == ("0.00400" if stop else None)
        assert db.scalar(select(m.Position)).anchor["sl"] == "1.10000"
        assert acct.snapshot["orders"][0]["sl"] == "1.10000"
        assert not db.scalar(select(m.Command))


def test_replacement_opening_identity_requires_receipt(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    handoff(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09400")
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        order = dict(acct.snapshot["orders"][0], open_time="2026.12.16 00:00:00")
        positions.enrich_orders(db, acct, [order])
        assert "position" not in order
        link = db.scalar(select(m.PositionOrder).where(m.PositionOrder.ticket == order["ticket"],
            m.PositionOrder.previous_ticket.is_not(None)))
        link.opened = order["open_time"]
        link.facts = {**link.facts, "order":order}
        db.flush()
        current = dict(order)
        positions.enrich_orders(db, acct, [current])
        assert current["position"]["position_id"] == link.position_id
        reused = dict(order, open_time="2026.12.17 00:00:00")
        positions.enrich_orders(db, acct, [reused])
        assert "position" not in reused
    terminal.close()


def test_rule_quotes_belong_to_each_live_holding(database, account_id):
    with database.begin() as db:
        acct = service.account(db,account_id)
        orders = [external_order("210"),dict(external_order("211"),open_price="1.10100",sl="1.10500")]
        acct.snapshot = {**acct.snapshot,"orders":orders}
        quote(acct,"1.09800")
        request=prepare(db,acct,external_spec(orders))
        plan=service.apply_plan(db,acct,request)
        by_ticket={r["ticket"]:r for r in plan["rules"]}
        assert Decimal(by_ticket["210"]["level"])==Decimal("1.097")
        assert Decimal(by_ticket["211"]["progress_r"])==Decimal("0.75")
        assert Decimal(by_ticket["210"]["progress_r"])!=Decimal("0.75")
        assert by_ticket["211"]["side"]=="Ask"
        acct.snapshot["quotes"]["EURUSD"]["observed_at"]-=60000
        stale=service.plan_view(db,db.get(m.Plan,request.plan_id))
        assert all(r["state"]=="stale" and "quote" not in r for r in stale["rules"])


@pytest.mark.parametrize("full", [False, True])
def test_manual_reduction_supersedes_triggered_exit_requires_impact(database,account_id,tmp_path,full):
    terminal=MockTerminal(tmp_path/"manual.db",snapshot().model_dump())
    _,target=handoff(database,account_id,terminal)
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09400")
        order=acct.snapshot["orders"][0]
        intent=dict(action="close",symbol="EURUSD",rule_version="v1",ticket=order["ticket"],
            expected_order_hash=order_hash(order),lots=order["lots"] if full else "0.05",max_spread="0.001",max_deviation="0.001",max_loss_usd="100")
        draft=service.save_plan(db,acct,s.SavePlan(account_id=acct.id,expected_version=0,idempotency_key="once",
            spec=dict(spec(),steps=[dict(id="manual",intent=intent)])))
        pid=draft["id"]
        query=s.ApprovePlan(account_id=acct.id,plan_id=pid,version=1,digest=draft["digest"],idempotency_key="confirm")
        with pytest.raises(CapabilityError) as stale:
            service.approve_plan(db,acct,query)
        assert stale.value.code=="REVIEW_CHANGED"
        check=service.preview(db,acct,db.get(m.Plan,pid))
        assert check["manual_impacts"][0]["manager_plan_id"]==target.plan_id
        assert check["manual_impacts"][0]["skipped"]==[dict(step_id="half",module="exit")]
        service.approve_plan(db,acct,query.model_copy(update={"impact_digest":check["impact_digest"]}))
        service.submit_command(db,acct,s.SubmitCommand(account_id=acct.id,plan_id=pid,version=1,
            step_id="manual",idempotency_key="manual"))
        management.tick(db,acct)
    roundtrip(database,account_id,terminal)
    with database.begin() as db:
        from alerts.trading.handoff import verified_order
        acct=service.account(db,account_id)
        if full:
            from alerts.trading import workflow
            from alerts.trading.manual import settle_closes

            plan = db.get(m.Plan, pid)
            original = acct.snapshot
            closed = next(h for h in original["history"] if h["ticket"] == order["ticket"])
            for overrides in (dict(history=[]), dict(orders=[order]),
                              dict(history=[dict(closed, lots="0.01")]),
                              dict(history=[dict(closed, open_time="2000.01.01 00:00:00")])):
                acct.snapshot = {**original, **overrides}
                settle_closes(db, acct, [plan])
                assert plan.state == "approved"
            acct.snapshot = original
            management.tick(db, acct)
            management.tick(db, acct)
            db.flush()
            assert plan.state == "completed"
            assert workflow.read(db, acct, only=pid)[0]["workflow"]["group"] == "ended"
            assert len(list(db.scalars(select(m.Event).where(
                m.Event.plan_id == pid, m.Event.kind == "plan_completed")))) == 1
            terminal.close()
            return
        quote(acct,"1.09300")
        management.tick(db,acct)
        assert db.get(m.Plan, pid).state != "completed"
        assert len(list(db.scalars(select(m.Command))))==3
        state=db.get(m.ConditionState,(target.plan_id,target.version,"half"))
        assert state.evidence["reason"]=="MANUAL_REDUCTION"
        pos=db.scalar(select(m.Position))
        assert Decimal(verified_order(db,acct,pos)["lots"])==Decimal(".05")
        acct.snapshot["orders"][0]["sl"]="1.10200"
        with pytest.raises(CapabilityError) as changed:
            verified_order(db,acct,pos)
        assert changed.value.code=="MANUAL_POSITION_CONFLICT"
    terminal.close()


@pytest.mark.parametrize("combine", [False, True])
def test_external_group_is_opt_in_and_survives_transfer(database, account_id, combine):
    with database.begin() as db:
        acct = service.account(db, account_id)
        orders = [external_order(str(n)) for n in (10, 11)]
        acct.snapshot = {**acct.snapshot, "orders": orders}
        body = external_spec(orders)
        if combine:
            body["group_external"] = True
        q = prepare(db, acct, body)
        check = service.preview(db, acct, db.get(m.Plan, q.plan_id))
        assert check["group_external"] is combine
        service.apply_plan(db, acct, q)
        query = s.PositionQuery(account_id=account_id)
        items = positions.list_positions(db, acct, query)["items"]
        groups = {item["position_id"]: item["group_id"] for item in items}
        assert len(set(groups.values())) == (1 if combine else 2)
        assert len(list(db.scalars(select(m.TradingGroup)))) == len(set(groups.values()))
        service.apply_plan(db, acct, prepare(db, acct, transfer_spec(items[0])))
        assert groups == {item["position_id"]: item["group_id"]
                          for item in positions.list_positions(db, acct, query)["items"]}
        assert not db.scalar(select(m.Command))


def test_group_external_needs_multiple_new_positions_and_strict_consent():
    with pytest.raises(ValueError):
        s.PlanSpec(**external_spec([external_order("10")]), group_external=True)
    with pytest.raises(ValueError):
        s.PlanSpec(**external_spec([external_order("10"), external_order("11")]), group_external="true")


@pytest.mark.parametrize("change",["complete","missing","partial","other_time","offline","transient"])
def test_broker_exit_conserves_ownership(database,account_id,change):
    from alerts.trading import bridge

    order=external_order("99")
    with database.begin() as db:
        acct=service.account(db,account_id)
        acct.snapshot={**acct.snapshot,"orders":[order],
                       "broker_clock":int(datetime(2026,12,15,10,15,tzinfo=timezone.utc).timestamp())}
        q=prepare(db,acct,external_spec([order]))
        service.apply_plan(db,acct,q)
    closed=dict(order,status="closed",close_price=order["sl"],open_time=order["broker_time"],
        broker_time="2026.12.15 10:30:00")
    if change=="other_time":
        closed["open_time"]="2026.12.15 10:01:00"
    if change=="partial":
        closed["lots"]="0.05"
    for seq in (2,3):
        with database.begin() as db:
            acct=service.account(db,account_id)
            data=snapshot().model_dump()
            data.update(sequence=seq,history=[] if change=="missing" else [closed,closed],
                        broker_online=change!="offline",complete=change!="transient")
            bridge.sync(db,acct,1,s.Snapshot.model_validate(data))
            management.tick(db,acct)
            pos=db.scalar(select(m.Position))
            grant=db.scalar(select(m.Assignment))
            complete=change=="complete"
            assert (pos.status=="closed")==complete
            assert (Decimal(pos.remaining_lots)==0)==complete
            assert (grant.ended_at is not None)==complete
            assert (db.get(m.Plan,q.plan_id).state=="completed")==complete
            assert not db.scalar(select(m.Command.id))


@pytest.mark.parametrize("stage",["dispatch","file","receipt","legacy_ea"])
def test_ticket_reuse_is_fenced_through_receipt(database,account_id,tmp_path,stage):
    import json

    from alerts.trading import bridge

    from adapters.mt4.agent.files import FileTerminal

    original=external_order("99")
    original.update(open_time=original["broker_time"])
    reused=dict(original,open_time="2026.12.16 10:00:00")
    with database.begin() as db:
        acct=service.account(db,account_id)
        acct.snapshot={**acct.snapshot,"orders":[original]}
        service.apply_plan(db,acct,prepare(db,acct,external_spec([original])))
        quote(acct,"1.09700")
        management.tick(db,acct)
        cmd=db.scalar(select(m.Command))
        assert cmd.state=="accepted"
        if stage=="dispatch":
            acct.snapshot={**acct.snapshot,"orders":[reused]}
        if stage=="legacy_ea":
            acct.snapshot={**acct.snapshot,"ticket_identity_v1":False}
        frame=bridge.dispatch(db,acct,1)
        if stage in {"dispatch","legacy_ea"}:
            assert not frame and cmd.state==("accepted" if stage=="legacy_ea" else "rejected")
            if stage=="legacy_ea":
                acct.snapshot={**acct.snapshot,"ticket_identity_v1":True}
                assert bridge.dispatch(db,acct,1)["command_id"]==cmd.id
        elif stage=="file":
            file=tmp_path/"snapshot.json"
            file.write_text(json.dumps({**acct.snapshot,"orders":[reused]}))
            terminal=FileTerminal(tmp_path,acct.identity)
            with pytest.raises(ValueError,match="order changed"):
                terminal.execute(frame)
            assert not (tmp_path/"command.tsv").exists()
            file.write_text(json.dumps(acct.snapshot))
            terminal.execute(frame)
            assert (tmp_path/"command.tsv").read_text().strip().split("\t")[27:]==[original["open_time"],"sell"]
            terminal.lock.close()
        else:
            bridge.receipt(db,acct,1,s.Receipt(command_id=cmd.id,state="succeeded",
                evidence={"intent_hash":frame["intent_hash"],"broker_verified":True,
                          "order":dict(reused,sl=cmd.payload["sl"])}))
            assert cmd.state=="unknown"
        assert db.scalar(select(m.Assignment)).ended_at is None
        assert Decimal(db.scalar(select(m.Position)).remaining_lots)==Decimal("0.10")


@pytest.mark.parametrize("stage", ["file_precondition_v1", "ea_preflight_v1"])
def test_durable_precondition_refusal_survives_transport_loss(database,account_id,tmp_path,stage):
    from alerts.trading import bridge

    from adapters.mt4.agent.journal import Journal

    order=external_order("99")
    with database.begin() as db:
        acct=service.account(db,account_id)
        acct.snapshot={**acct.snapshot,"orders":[order]}
        service.apply_plan(db,acct,prepare(db,acct,external_spec([order])))
        quote(acct,"1.09700")
        management.tick(db,acct)
        frame=bridge.dispatch(db,acct,1)
        key=frame["command_id"]
        journal=Journal(tmp_path/"journal.db")
        assert journal.receive(frame)
        refusal=dict(command_id=key,state="rejected",evidence=dict(intent_hash=frame["intent_hash"],
            stage=stage,not_submitted=True,generation=1,journal_recovered=True))
        journal.save_result(key,refusal)
        journal.close()
    with database.begin() as db:
        acct=service.account(db,account_id)
        acct.observed_at=0
        generation=bridge.connect(db,acct,"test-token")
        cmd=db.get(m.Command,key)
        assert cmd.state=="unknown"
        journal=Journal(tmp_path/"journal.db")
        refusal=journal.result(key)
        journal.close()
        bridge.receipt(db,acct,generation,s.Receipt(**{**refusal,"evidence":{**refusal["evidence"],"generation":2}}))
        assert cmd.state=="unknown"
        bridge.receipt(db,acct,generation,s.Receipt(**refusal))
        assert cmd.state=="rejected" and not bridge.dispatch(db,acct,generation)
        assert not (tmp_path/"command.tsv").exists()


@pytest.mark.parametrize("before,legacy,late", [(True,False,False),(False,False,False),(True,True,False),(True,False,True)])
def test_settlement_uses_only_managed_bridge_exits(database,account_id,before,legacy,late):
    from alerts.trading import bridge

    order=external_order("99")
    part=dict(order,lots="0.05",status="closed",open_time=order["broker_time"],
              broker_time="2026.12.15 11:00:00",close_price="1.10000")
    if before:
        order["lots"]="0.05"
    with database.begin() as db:
        acct=service.account(db,account_id)
        snap=snapshot().model_dump()
        snap.update(sequence=2,orders=[order],history=[part] if before and not late else [],
                    broker_clock=int(datetime(2026,12,15,11 if before else 10,30,tzinfo=timezone.utc).timestamp()))
        bridge.sync(db,acct,1,s.Snapshot.model_validate(snap))
        service.apply_plan(db,acct,prepare(db,acct,external_spec([order])))
        if legacy:
            leg=db.scalar(select(m.PositionOrder))
            leg.facts={key:value for key,value in leg.facts.items() if key not in {"prior_exits","broker_boundary"}}
        snap.update(sequence=3,orders=[dict(order,lots="0.05")],history=[] if late else [part])
        bridge.sync(db,acct,1,s.Snapshot.model_validate(snap))
    with database.begin() as db:
        acct=service.account(db,account_id)
        snap=snapshot().model_dump()
        final=dict(part,broker_time="2026.12.15 12:00:00")
        snap.update(sequence=4,history=[part] if legacy or late else [part,final] if before else [final])
        bridge.sync(db,acct,1,s.Snapshot.model_validate(snap))
        assert db.scalar(select(m.Position)).status==("open" if legacy or late else "closed")
        if legacy or late:
            assert db.scalar(select(m.Assignment)).ended_at is None


def test_legacy_pending_fill_replay_keeps_the_plan_that_adopted_the_position(database,account_id,tmp_path):
    from alerts.trading import bridge

    terminal=MockTerminal(tmp_path/"broker.db",snapshot().model_dump())
    try:
        with database.begin() as db:
            acct=service.account(db,account_id)
            q=approved(db,acct)
            rev=db.get(m.Revision,(q.plan_id,1))
            rev.spec={**rev.spec,"steps":[{"id":"entry","intent":intent(order_type="buy_stop",price="1.10100")}]}
            service.submit_command(db,acct,q)
        frame,_=roundtrip(database,account_id,terminal)
        snap=terminal.snapshot()
        live={**snap["orders"][0],"status":"position","order_type":"buy"}
        with database.begin() as db:
            acct=service.account(db,account_id)
            service.control_plan(db,acct,s.ControlPlan(account_id=acct.id,plan_id=q.plan_id,version=1,
                control="stop_management",idempotency_key="stop-old-entry"))
            # Legacy versions recorded this event without Position or Assignment rows.
            service.event(db,acct,"broker_entry_filled",{"order":live},key="fill:"+frame["command_id"],
                          plan_id=q.plan_id,command_id=frame["command_id"])
            acct.snapshot={**acct.snapshot,"orders":[live]}
            target=prepare(db,acct,external_spec([live]))
            service.apply_plan(db,acct,target)
            bridge.sync(db,acct,1,s.Snapshot(**{**snap,"orders":[live],"sequence":acct.sequence+1,
                                                "captured_at":now_ms(),"history_truncated":False}))
            assert len(list(db.scalars(select(m.Position))))==1
            assert [row.plan_id for row in db.scalars(select(m.Assignment).where(m.Assignment.ended_at.is_(None)))]==[target.plan_id]
    finally:
        terminal.close()


def test_paused_managed_plan_keeps_resume_decision(database, account_id):
    from alerts.trading import workflow, workflow_actions

    with database.begin() as db:
        acct = service.account(db, account_id)
        orders = [external_order("10")]
        acct.snapshot = {**acct.snapshot, "orders": orders}
        q = prepare(db, acct, external_spec(orders))
        service.apply_plan(db, acct, q)
        workflow_actions.change(db, acct, s.WorkflowControl(account_id=acct.id, plan_id=q.plan_id,
            version=1, approved_version=1, control_seq=0, control="pause_risk", idempotency_key="pause"))
        w = workflow.read(db, acct)[0]["workflow"]
        assert w["group"] == "watching" and w["phase"] == "paused_managed"
        assert w["running"] and w["managing"]
        assert any(a["action"] == "resume" and a["available"] for a in w["actions"])
        service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=q.plan_id, version=1,
            control_seq=w["control_seq"], control="activate", idempotency_key="resume"))
        assert db.get(m.Plan, q.plan_id).state == "active"
        assert not db.scalar(select(m.Command))
