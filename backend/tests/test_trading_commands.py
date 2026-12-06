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


def snapshot():
    at = now_ms()
    return s.Snapshot(identity={"broker": "mock", "server": "demo", "login": "123456",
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


def test_live_binding_rejected_and_snapshot_identity_fenced(database, account_id):
    with pytest.raises(ValueError):
        s.Identity.model_validate({**snapshot().identity.model_dump(), "environment": "live"})
    with database.begin() as db:
        a = service.account(db, account_id)
        wrong = snapshot()
        wrong.identity.login = "99999"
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
