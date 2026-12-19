"""Exercise the shared Interface, including crash/retry and approval boundaries."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from alerts.capabilities.actions import build_registry
from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import bridge, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.domain import check_intent, digest, order_hash
from sqlalchemy import select


def snapshot():
    at = now_ms()
    return s.Snapshot(ticket_identity_v1=True, file_ticket_identity_v1=True, pending_fill_identity_v1=True,
        pending_expiry_v1=True, split_pending_expiry_v1=True, pending_expiry_receipt_v1=True,
        broker_credit="0", closed_net="0", cash_operations=[], broker_clock=at // 1000, identity={"broker": "mock", "server": "demo", "login": "123456",
        "environment": "demo", "currency": "USD", "terminal_id": "isolated-mock"},
        sequence=1, captured_at=at, ea_online=True, broker_online=True, trading_allowed=True,
        balance="10000", equity="10000", free_margin="10000", instruments=[{
            "symbol": "EURUSD", "version": "v1", "tick_size": "0.00001", "tick_value": "1",
            "lot_min": "0.01", "lot_step": "0.01", "lot_max": "10", "stop_distance": "0.00010",
            "freeze_distance": "0", "margin_per_lot": "1000", "trade_allowed": True}],
        quotes={"EURUSD": {"bid": "1.10000", "ask": "1.10010", "observed_at": at, "broker_time": "native"}},
        orders=[], history=[], history_from=None, history_truncated=True, complete=True)


def intent(**changes):
    return {"action": "open", "symbol": "EURUSD", "rule_version": "v1", "order_type": "buy",
            "lots": "0.10", "price": "1.10010", "sl": "1.09000", "tp": "1.12000",
            "max_spread": "0.00030", "max_deviation": "0.00020", "max_loss_usd": "200", **changes}


@pytest.fixture
def account_id(database):
    snap = snapshot()
    with database.begin() as db:
        a = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("test-token"), enabled=True,
                      snapshot=snap.model_dump(), observed_at=now_ms(), generation=1, sequence=1)
        db.add(a)
        db.flush()
        return a.id


def draft(db, acct, **changes):
    q = s.SavePlan(account_id=acct.id, idempotency_key="draft", expected_version=0,
        spec={"title": "Synthetic protected demo", "expires_at": now_ms() + 300_000,
              "max_account_risk_usd": "400", "steps": [{"id": "entry", "intent": intent(**changes)}]})
    return service.idempotent(db, acct, q, service.save_plan)


def approved(db, acct):
    p = draft(db, acct)
    service.idempotent(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=p["id"], version=1,
                       digest=p["digest"], idempotency_key="approve"), service.approve_plan)
    return s.SubmitCommand(account_id=acct.id, plan_id=p["id"], version=1, step_id="entry", idempotency_key="entry-1")


def test_unapproved_and_assistant_cannot_approve(database, account_id):
    with database.begin() as db:
        a = service.account(db, account_id)
        p = draft(db, a)
        with pytest.raises(CapabilityError, match="approved"):
            service.submit_command(db, a, s.SubmitCommand(account_id=a.id, plan_id=p["id"], version=1,
                                                        step_id="entry", idempotency_key="entry"))
        with pytest.raises(CapabilityError, match="granted"):
            service.account(db, account_id, SimpleNamespace(agent_id="assistant"))
    names = {c.name for c in build_registry().visible(frozenset({"trading:write", "trading:read"}))}
    assert "trading_save_plan" in names and "trading_submit_command" in names
    assert not any("approv" in name for name in names)


@pytest.mark.parametrize("expired", [False, True])
def test_archive_unapproved_draft_preserves_history(database, account_id, expired):
    with database.begin() as db:
        a = service.account(db, account_id)
        p = draft(db, a)
        rev = db.get(m.Revision, (p["id"], 1))
        if expired:
            rev.spec = {**rev.spec, "expires_at": now_ms() - 1}
            rev.digest = digest(rev.spec)
        q = s.ControlPlan(account_id=a.id, plan_id=p["id"], version=1,
                          control="archive", idempotency_key="archive")
        with pytest.raises(CapabilityError, match="版本已变更"):
            service.idempotent(db, a, q.model_copy(update={"version": 2}), service.control_plan)
        result = service.idempotent(db, a, q, service.control_plan)
        assert result["state"] == "archived"
        assert result["spec"] == rev.spec
        assert result["approved_version"] is None and result["commands"] == []
        assert service.idempotent(db, a, q, service.control_plan) == result
        events = list(db.scalars(select(m.Event).where(m.Event.plan_id == p["id"], m.Event.kind == "plan_archived")))
        assert [event.payload for event in events] == [{"version": 1}]
        confirm = s.ApprovePlan(account_id=a.id, plan_id=p["id"], version=1,
                               digest=rev.digest, idempotency_key="approve")
        with pytest.raises(CapabilityError, match="计划已归档"):
            service.approve_plan(db, a, confirm)
        with pytest.raises(CapabilityError, match="计划已归档"):
            service.apply_plan(db, a, s.ApplyPlan(**confirm.model_dump(), approved_version=0, review_digest="a" * 64))
        with pytest.raises(CapabilityError, match="计划已归档"):
            service.save_plan(db, a, s.SavePlan(account_id=a.id, plan_id=p["id"], expected_version=1,
                spec={**p["spec"], "expires_at": now_ms() + 60_000}, idempotency_key="edit"))


def test_archived_plans_are_left_for_history_not_daily_pages(database, account_id):
    spec = {"title": "fixture", "expires_at": now_ms() + 60_000,
            "max_account_risk_usd": "5", "steps": []}
    with database.begin() as db:
        for index in range(21):
            plan_id = f"00000000-0000-0000-0000-{index:012d}"
            db.add(m.Plan(id=plan_id, account_id=account_id, version=1, approved_version=None, state="archived"))
            db.add(m.Revision(plan_id=plan_id, version=1, account_id=account_id,
                spec=spec, digest=digest([plan_id])))
        active_id = "ffffffff-ffff-ffff-ffff-ffffffffffff"
        db.add(m.Plan(id=active_id, account_id=account_id, version=1, approved_version=1, state="active"))
        db.add(m.Revision(plan_id=active_id, version=1, account_id=account_id,
            spec=spec, digest=digest([active_id]), approved_at=now_ms()))
    with database.begin() as db:
        result = service.state(db, service.account(db, account_id))
        assert result["page"]["plans_total"] == 1
        assert result["page"]["next_plan_offset"] is None
        assert result["plans"][0]["id"] == active_id


def test_rejected_entry_is_returned_before_generic_active_plans(database, account_id):
    spec = {"title": "fixture", "expires_at": now_ms() + 60_000,
            "max_account_risk_usd": "5", "steps": []}
    with database.begin() as db:
        for index in range(20):
            plan_id = f"00000000-0000-0000-0000-{index:012d}"
            db.add(m.Plan(id=plan_id, account_id=account_id, version=1, approved_version=1, state="active"))
            db.add(m.Revision(plan_id=plan_id, version=1, account_id=account_id,
                spec=spec, digest=digest([plan_id])))
        rejected_id = "ffffffff-ffff-ffff-ffff-ffffffffffff"
        db.add(m.Plan(id=rejected_id, account_id=account_id, version=1, approved_version=1, state="stopped"))
        db.add(m.Revision(plan_id=rejected_id, version=1, account_id=account_id,
            spec=spec, digest=digest([rejected_id]), approved_at=now_ms()))
        db.add(m.Command(id="rejected-entry", account_id=account_id, request_id="rejected-entry",
            plan_id=rejected_id, version=1, step_id="entry", intent_hash=digest("rejected-entry"),
            payload={"action": "open", "symbol": "EURUSD", "order_type": "buy"},
            state="rejected", generation=1, expires_at=now_ms(), result={"code": "RISK_LIMIT"}))
    with database.begin() as db:
        result = service.state(db, service.account(db, account_id))
        assert result["page"]["plans_total"] == 21
        assert rejected_id in {plan["id"] for plan in result["plans"]}


def test_http_mcp_retry_has_one_durable_command(database, account_id):
    with database.begin() as db:
        a = service.account(db, account_id)
        q = approved(db, a)
        first = service.submit_command(db, a, q)
        assert first["state"] == "accepted"
        second = service.submit_command(db, a, q.model_copy(update={"idempotency_key": "other-key"}))
        assert second["id"] == first["id"]
    # New Session stands in for an API restart; old keys still resolve before freshness checks.
    with database.begin() as db:
        a = service.account(db, account_id)
        a.observed_at = 1
        assert service.submit_command(db, a, q)["id"] == first["id"]
        with pytest.raises(CapabilityError, match="another intent"):
            service.submit_command(db, a, q.model_copy(update={"step_id": "different"}))


def test_dispatch_commit_then_reconnect_never_resends(database, account_id):
    with database.begin() as db:
        a = service.account(db, account_id)
        q = approved(db, a)
        cmd = service.submit_command(db, a, q)
    with database.begin() as db:
        a = service.account(db, account_id)
        frame = bridge.dispatch(db, a, 1)
        assert frame["command_id"] == cmd["id"]
    with database.begin() as db:
        a = service.account(db, account_id)
        a.observed_at = 1
        assert bridge.connect(db, a, "test-token") == 2
        assert service.get_command(db, a, cmd["id"])["state"] == "unknown"
        assert bridge.dispatch(db, a, 2) is None
        assert "RESULT_UNKNOWN" in service.state(db, a)["blockers"]
        with pytest.raises(CapabilityError, match="superseded"):
            bridge.dispatch(db, a, 1)


def test_unknown_freezes_every_mutation_entrypoint(database, account_id):
    with database.begin() as db:
        a = service.account(db, account_id)
        q = approved(db, a)
        command = service.submit_command(db, a, q)
        db.get(m.Command, command["id"]).state = "unknown"
        with pytest.raises(CapabilityError, match="frozen"):
            service.save_plan(db, a, s.SavePlan(account_id=a.id, expected_version=0,
                idempotency_key="new", spec={"title": "new", "expires_at": now_ms() + 10000,
                "max_account_risk_usd": "100", "steps": [{"id": "entry", "intent": intent()}]}))
        with pytest.raises(CapabilityError, match="frozen"):
            service.approve_plan(db, a, s.ApprovePlan(account_id=a.id, plan_id=q.plan_id,
                version=1, digest="0" * 64, idempotency_key="approve-new"))
        with pytest.raises(CapabilityError, match="frozen"):
            service.control_plan(db, a, s.ControlPlan(account_id=a.id, plan_id=q.plan_id,
                version=1, control="pause_entries", idempotency_key="pause"))


def test_receipt_success_requires_broker_evidence(database, account_id):
    with database.begin() as db:
        a = service.account(db, account_id)
        cmd = service.submit_command(db, a, approved(db, a))
        bridge.dispatch(db, a, 1)
        with pytest.raises(CapabilityError, match="broker-verified"):
            bridge.receipt(db, a, 1, s.Receipt(command_id=cmd["id"], state="succeeded", evidence={}))
        bridge.receipt(db, a, 1, s.Receipt(command_id=cmd["id"], state="succeeded",
                                         evidence={"broker_verified": True, "intent_hash": digest(cmd["payload"]), "order": {
                                             "ticket": "42", "symbol": "EURUSD", "order_type": "buy", "lots": "0.10",
                                             "open_price": "1.10010", "sl": "1.09000", "tp": "1.12000",
                                             "status": "position", "broker_time": "native"}}))
        bridge.receipt(db, a, 1, s.Receipt(command_id=cmd["id"], state="unknown", evidence={}))
        assert service.get_command(db, a, cmd["id"])["state"] == "succeeded"


@pytest.mark.parametrize("changes,violation", [
    ({"sl": "1.08000"}, "initial_sl_changed"),
    ({"tp": "0"}, "initial_tp_changed"),
    ({"open_price": "1.10100"}, "opening_price_outside_approved_limit"),
])
def test_executed_open_outside_approved_intent_freezes_account(database, account_id, changes, violation):
    with database.begin() as db:
        acct = service.account(db, account_id)
        cmd = service.submit_command(db, acct, approved(db, acct))
        bridge.dispatch(db, acct, 1)
        fact = {"ticket": "42", "symbol": "EURUSD", "order_type": "buy", "lots": "0.10",
                "open_price": "1.10010", "sl": "1.09000", "tp": "1.12000", "status": "position",
                "broker_time": "native", **changes}
        bridge.receipt(db, acct, 1, s.Receipt(command_id=cmd["id"], state="succeeded",
            evidence={"broker_verified": True, "intent_hash": digest(cmd["payload"]), "order": fact}))
        result = service.get_command(db, acct, cmd["id"])
        assert result["state"] == "unknown"
        assert violation in result["result"]["protection_violations"]
        assert "RESULT_UNKNOWN" in service.state(db, acct)["blockers"]


@pytest.mark.parametrize("already_synced", [False, True])
def test_slippage_checks_actual_account_risk_without_double_count(database, account_id, already_synced):
    with database.begin() as db:
        acct = service.account(db, account_id)
        q = approved(db, acct)
        rev = db.get(m.Revision, (q.plan_id, 1))
        rev.spec = {**rev.spec, "max_account_risk_usd": "101"}
        cmd = service.submit_command(db, acct, q)
        bridge.dispatch(db, acct, 1)
        fact = {"ticket": "42", "symbol": "EURUSD", "order_type": "buy", "lots": "0.10",
                "open_price": "1.10020", "sl": "1.09000", "tp": "1.12000", "status": "position", "broker_time": "native"}
        if already_synced:
            acct.snapshot = {**acct.snapshot, "orders": [fact]}
        bridge.receipt(db, acct, 1, s.Receipt(command_id=cmd["id"], state="succeeded",
            evidence={"broker_verified": True, "intent_hash": digest(cmd["payload"]), "order": fact}))
        result = service.get_command(db, acct, cmd["id"])
        assert result["state"] == "unknown"
        assert result["result"]["protection_violations"] == ["filled_account_risk_outside_approved_limit"]


def test_pending_modify_risk_uses_new_entry_price(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        order = {"ticket": "42", "symbol": "EURUSD", "order_type": "buy_limit", "lots": "0.10",
                 "open_price": "1.09800", "sl": "1.09000", "tp": "1.12000", "status": "pending", "broker_time": "native"}
        acct.snapshot = {**acct.snapshot, "orders": [order]}
        payload = intent(action="modify", order_type=None, ticket="42", expected_order_hash=order_hash(order),
                         price="1.09900", max_loss_usd="85")
        with pytest.raises(CapabilityError, match="Modified protection"):
            check_intent(acct, payload, now_ms(), risk_limit="400")


def test_partial_close_and_omitted_protection(database, account_id):
    with database.begin() as db:
        a = service.account(db, account_id)
        order = {"ticket": "42", "symbol": "EURUSD", "order_type": "buy", "lots": "0.10",
                 "open_price": "1.10000", "sl": "1.09000", "tp": "1.12000", "status": "position",
                 "broker_time": "native", "commission": "0", "swap": "0", "profit": "0"}
        snap = deepcopy(a.snapshot)
        snap["orders"] = [order]
        a.snapshot = snap
        base = {"action": "modify", "symbol": "EURUSD", "rule_version": "v1", "ticket": "42",
                "expected_order_hash": order_hash(order), "max_spread": "0.001", "max_deviation": "0.001",
                "max_loss_usd": "200", "sl": "1.09500"}
        check_intent(a, base, now_ms(), risk_limit="400")
        assert "tp" not in s.Action.model_validate(base).model_dump(exclude_unset=True)
        close = {**base, "action": "close", "lots": "0.05"}
        check_intent(a, close, now_ms(), risk_limit="400")
        with pytest.raises(CapabilityError, match="step"):
            check_intent(a, {**close, "lots": "0.055"}, now_ms(), risk_limit="400")
        with pytest.raises(CapabilityError, match="changed"):
            check_intent(a, {**close, "expected_order_hash": "0" * 64}, now_ms(), risk_limit="400")


@pytest.mark.parametrize("field,value", [("lots", 0.1), ("price", "NaN"), ("sl", "Infinity")])
def test_decimal_contract_rejects_floats_and_nonfinite(field, value):
    with pytest.raises(ValueError):
        s.Action.model_validate(intent(**{field: value}))


def test_unknown_environment_rejected_and_live_snapshot_identity_fenced(database, account_id):
    with pytest.raises(ValueError):
        s.Identity.model_validate({**snapshot().identity.model_dump(), "environment": "unrecognized"})
    with database.begin() as db:
        a = service.account(db, account_id)
        wrong = snapshot()
        wrong.identity.environment = "live"
        with pytest.raises(CapabilityError, match="match binding"):
            bridge.sync(db, a, 1, wrong)


def test_modified_draft_does_not_change_approved_revision(database, account_id):
    with database.begin() as db:
        a = service.account(db, account_id)
        q = approved(db, a)
        original = db.get(m.Revision, (q.plan_id, 1)).spec
        edit = s.SavePlan(account_id=a.id, plan_id=q.plan_id, expected_version=1, idempotency_key="edit",
                          spec={**original, "title": "unapproved change"})
        service.idempotent(db, a, edit, service.save_plan)
        assert db.get(m.Revision, (q.plan_id, 1)).spec == original
        assert service.submit_command(db, a, q)["version"] == 1
        with pytest.raises(CapabilityError, match="approved"):
            service.submit_command(db, a, q.model_copy(update={"version": 2, "idempotency_key": "new"}))


def test_modify_checks_other_positions_and_explicit_clear_policy(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        order = {'ticket': 'one', 'symbol': 'EURUSD', 'order_type': 'buy', 'lots': '0.10',
                 'open_price': '1.10000', 'sl': '1.09900', 'tp': '1.12000', 'status': 'position', 'broker_time': 'native'}
        other = {**order, 'ticket': 'two', 'sl': '1.09100'}
        acct.snapshot = {**acct.snapshot, 'orders': [order, other]}
        payload = {k: v for k, v in intent().items() if k in
                   {'symbol', 'rule_version', 'max_spread', 'max_deviation', 'max_loss_usd'}}
        payload.update(action='modify', ticket='one', expected_order_hash=order_hash(order), sl='1.09700')
        with pytest.raises(CapabilityError, match='Cumulative'):
            check_intent(acct, payload, now_ms(), risk_limit='100')
        payload['sl'] = '0'
        with pytest.raises(CapabilityError, match='止损'):
            check_intent(acct, payload, now_ms(), risk_limit='400')
        payload['protection_policy'] = 'explicit_clear_sl_demo_v1'
        with pytest.raises(CapabilityError, match='止损'):
            check_intent(acct, payload, now_ms(), risk_limit='400')


def test_overview_totals_are_not_first_page_counts(database,account_id,monkeypatch):
    from alerts.trading import supervision
    from test_trading_handoff import external_order

    calls=[]
    monkeypatch.setattr(supervision,"unavailable",lambda db,spec,account_id:calls.append(account_id))
    with database.begin() as db:
        acct=service.account(db,account_id)
        acct.snapshot={**acct.snapshot,"orders":[external_order(str(i)) for i in range(201)]+[
            dict(external_order("999"),status="pending",order_type="sell_stop")]}
        for i in range(23):
            p=m.Plan(id=f"p{i}",account_id=account_id,version=1,approved_version=1,state="active")
            db.add(p)
            db.add(m.Revision(plan_id=p.id,version=1,account_id=account_id,digest=digest([p.id]),
                spec=dict(title="test",expires_at=now_ms()+60000,steps=[])))
    with database.begin() as db:
        acct=service.account(db,account_id)
        result=service.state(db,acct,s.StateQuery(account_id=account_id,plan_offset=20,order_offset=200))
        assert len(result["plans"])==3 and len(result["snapshot"]["orders"])==2
        assert result["page"]["watching_total"]==23 and len(calls)==4
        assert result["page"]["positions_total"]==201 and result["page"]["pending_total"]==1


@pytest.mark.parametrize("mode", ["ok","reused","missing"])
def test_legacy_ticket_approval_requires_preexisting_opening(database,account_id,mode):
    from alerts.trading import archive

    order=dict(ticket="42",symbol="EURUSD",lots="0.10",order_type="buy_limit",open_price="1.09900",
        sl="1.09000",tp="1.12000",status="pending",broker_time="2026.12.01 10:00:00")
    with database.begin() as db:
        acct=service.account(db,account_id)
        acct.snapshot={**acct.snapshot,"orders":[order]}
        if mode!="missing":
            archive.capture(db,acct,acct.snapshot,{})
        cancel={k:v for k,v in intent().items() if k in
            {"symbol","rule_version","max_loss_usd","max_spread","max_deviation"}}
        cancel.update(action="cancel",ticket="42",expected_order_hash=order_hash(order,legacy=True))
        body=dict(title="Legacy",expires_at=now_ms()+300000,max_account_risk_usd="400",
            steps=[dict(id="cancel",intent=cancel)])
        plan=m.Plan(account_id=acct.id,version=1,approved_version=1,state="approved")
        db.add(plan)
        db.flush()
        rev=m.Revision(plan_id=plan.id,version=1,account_id=acct.id,spec=body,digest=digest(body),approved_at=now_ms())
        db.add(rev)
        db.flush()
        q=s.SubmitCommand(account_id=acct.id,plan_id=plan.id,version=1,step_id="cancel",idempotency_key="legacy")
        if mode=="reused":
            acct.snapshot={**acct.snapshot,"orders":[dict(order,broker_time="2026.12.02 10:00:00")]}
        if mode!="ok":
            with pytest.raises(CapabilityError) as conflict:
                service.submit_command(db,acct,q)
            assert conflict.value.code=="TICKET_CONFLICT"
            return
        service.submit_command(db,acct,q)
        frame=bridge.dispatch(db,acct,1)
        assert frame["payload"]["expected_order_hash"]==order_hash(order)
        assert rev.digest==digest(rev.spec) and cancel["expected_order_hash"]==order_hash(order,legacy=True)


@pytest.mark.parametrize("capability", ["ticket_identity_v1", "pending_fill_identity_v1", "file_ticket_identity_v1"])
def test_mixed_executor_versions_cannot_open_without_protection_capability(database,account_id,capability):
    with database.begin() as db:
        acct=service.account(db,account_id)
        cmd=service.submit_command(db,acct,approved(db,acct))
        acct.snapshot={**acct.snapshot,capability:False}
        assert not bridge.dispatch(db,acct,1)
        assert db.get(m.Command,cmd["id"]).state=="rejected"


def test_reconnected_dispatch_waits_for_this_generation(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        command = service.submit_command(db, acct, approved(db, acct))
        acct.observed_at = 0
        generation = bridge.connect(db, acct, "test-token")
        assert bridge.dispatch(db, acct, generation) is None
        assert db.get(m.Command, command["id"]).state == "accepted"
        bridge.sync(db, acct, generation, snapshot().model_copy(update={"ticket_identity_v1": False}))
        assert bridge.dispatch(db, acct, generation) is None
        assert db.get(m.Command, command["id"]).state == "rejected"


def test_old_cancellation_history_without_opening_identity_stays_unknown(database, account_id):
    pending = {"ticket": "42", "symbol": "EURUSD", "lots": "0.10", "order_type": "buy_limit",
               "status": "pending", "open_price": "1.09900", "sl": "1.09000", "tp": "1.12000",
               "broker_time": "2026.12.01 10:00:00", "open_time": "2026.12.01 10:00:00"}
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "orders": [pending]}
        request = approved(db, acct)
        rev = db.get(m.Revision, (request.plan_id, 1))
        cancel = {k: v for k, v in intent().items() if k in
                  {"symbol", "rule_version", "max_loss_usd", "max_spread", "max_deviation"}}
        cancel.update(action="cancel", ticket="42", expected_order_hash=order_hash(pending))
        rev.spec = {**rev.spec, "steps": [{"id": "entry", "intent": cancel}]}
        command = service.submit_command(db, acct, request)
        assert bridge.dispatch(db, acct, 1)
        row = db.get(m.Command, command["id"])
        row.payload = {k: v for k, v in row.payload.items() if k != "expected_identity"}
        acct.observed_at = 0
        generation = bridge.connect(db, acct, "test-token")
        for _ in range(2):
            bridge.receipt(db, acct, generation, s.Receipt(command_id=row.id, state="succeeded", evidence={
                "broker_verified": True, "journal_recovered": True, "intent_hash": digest(row.payload),
                "reason": "cancellation confirmed by broker history",
                "order": {**pending, "status": "cancelled", "broker_time": "2026.12.01 11:00:00"},
            }))
            assert row.state == "unknown"
            assert row.result["confirmation_violations"] == ["legacy_cancellation_identity_missing"]
        assert bridge.dispatch(db, acct, generation) is None
