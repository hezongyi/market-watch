"""CHF money stays native; immutable USD budgets use fresh executable USDCHF."""

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import bridge, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.domain import check_intent, digest, order_hash
from test_trading_commands import account_id as account_id
from test_trading_commands import approved, draft, intent, snapshot


def chf(acct):
    acct.identity = {**acct.identity, "currency": "CHF"}
    snap = {**acct.snapshot, "identity": acct.identity,
            "usd_chf_quote": {"bid": "0.80", "ask": "0.82", "observed_at": now_ms(), "broker_time": "native"}}
    snap["instruments"] = [{**r, "tick_value": "0.80"} for r in snap["instruments"]]
    acct.snapshot = snap


def order():
    return {"ticket": "42", "symbol": "EURUSD", "order_type": "buy", "lots": "0.10",
            "open_price": "1.10010", "sl": "1.09000", "tp": "1.12000", "status": "position", "broker_time": "native"}


def test_chf_schema_and_single_account_usd_budgets(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        chf(acct)
        assert s.Snapshot.model_validate(acct.snapshot).identity.currency == "CHF"
        # 80.80 CHF costs 101 USD at Bid, not 98.54 USD at Ask.
        with pytest.raises(CapabilityError, match="USD budget"):
            check_intent(acct, intent(max_loss_usd="100"), now_ms(), risk_limit="400")
        check_intent(acct, intent(max_loss_usd="101"), now_ms(), risk_limit="101")
        acct.snapshot = {**acct.snapshot, "orders": [order()]}
        with pytest.raises(CapabilityError, match="Cumulative"):
            check_intent(acct, intent(), now_ms(), risk_limit="190")
        modify = {**intent(), "action": "modify", "ticket": "42", "expected_order_hash": order_hash(order()),
                  "sl": "1.09000", "max_loss_usd": "100"}
        with pytest.raises(CapabilityError, match="USD budget"):
            check_intent(acct, modify, now_ms(), risk_limit="400")


@pytest.mark.parametrize("quote", [None, {"bid": "0.80", "ask": "0.82", "observed_at": 1},
                                      {"bid": "0.80", "ask": "0.82", "observed_at": 9999999999999}])
def test_missing_stale_future_conversion_blocks_entry_but_allows_close(database, account_id, quote):
    with database.begin() as db:
        acct = service.account(db, account_id)
        chf(acct)
        acct.snapshot = {**acct.snapshot, "usd_chf_quote": quote, "orders": [order()]}
        with pytest.raises(CapabilityError, match="USDCHF"):
            check_intent(acct, intent(), now_ms(), risk_limit="400")
        close = {**intent(), "action": "close", "ticket": "42", "expected_order_hash": order_hash(order())}
        check_intent(acct, close, now_ms(), risk_limit="400")


def test_chf_margin_stays_native_and_risk_sizing_uses_usd(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        chf(acct)
        # Required native margin is 100 CHF; do not convert only one side.
        acct.snapshot = {**acct.snapshot, "free_margin": "110"}
        check_intent(acct, intent(), now_ms(), risk_limit="400")
        acct.snapshot = {**acct.snapshot, "free_margin": "90"}
        with pytest.raises(CapabilityError, match="margin"):
            check_intent(acct, intent(), now_ms(), risk_limit="400")
        acct.snapshot = {**acct.snapshot, "free_margin": "10000"}
        plan = draft(db, acct, sizing="risk_budget_usd_v1", max_loss_usd="50")
        service.approve_plan(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=plan["id"], version=1,
            digest=plan["digest"], idempotency_key="approve"))
        cmd = service.submit_command(db, acct, s.SubmitCommand(account_id=acct.id, plan_id=plan["id"],
            version=1, step_id="entry", idempotency_key="submit"))
        assert cmd["payload"]["lots"] == "0.04"


def test_chf_dispatch_rechecks_fx_and_receipt_freezes_if_conversion_lost(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        chf(acct)
        cmd = service.submit_command(db, acct, approved(db, acct))
        acct.snapshot = {**acct.snapshot, "usd_chf_quote": None}
        assert bridge.dispatch(db, acct, 1) is None
        assert db.get(m.Command, cmd["id"]).state == "rejected"
    with database.begin() as db:
        acct = service.account(db, account_id)
        chf(acct)
        plan = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="next-draft", spec={"title": "next", "expires_at": now_ms() + 60000,
            "max_account_risk_usd": "400", "steps": [{"id": "entry", "intent": intent()}]}))
        service.approve_plan(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=plan["id"], version=1,
            digest=plan["digest"], idempotency_key="approve-next"))
        cmd = service.submit_command(db, acct, s.SubmitCommand(account_id=acct.id, plan_id=plan["id"],
            version=1, step_id="entry", idempotency_key="submit-next"))
        bridge.dispatch(db, acct, 1)
        acct.snapshot = {**acct.snapshot, "usd_chf_quote": None}
        bridge.receipt(db, acct, 1, s.Receipt(command_id=cmd["id"], state="succeeded", evidence={
            "broker_verified": True, "intent_hash": digest(cmd["payload"]), "order": order()}))
        assert db.get(m.Command, cmd["id"]).state == "unknown"
        assert "filled_currency_conversion_unknown" in db.get(m.Command, cmd["id"]).result["protection_violations"]


def test_currency_identity_cannot_change_during_sync(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        snap = snapshot().model_copy(update={"identity": snapshot().identity.model_copy(update={"currency": "CHF"}), "sequence": 2})
        with pytest.raises(CapabilityError, match="match binding"):
            bridge.sync(db, acct, 1, snap)


@pytest.mark.parametrize("single_limit,account_limit,violation", [
    ("100", "400", "filled_risk_outside_approved_limit"),
    ("200", "100", "filled_account_risk_outside_approved_limit"),
])
def test_chf_fill_recomputes_both_usd_limits(database, account_id, single_limit, account_limit, violation):
    with database.begin() as db:
        acct = service.account(db, account_id)
        chf(acct)
        q = approved(db, acct)
        cmd = service.submit_command(db, acct, q)
        bridge.dispatch(db, acct, 1)
        # CHF weakens after dispatch. The same 80.80 CHF loss now costs 161.60 USD.
        acct.snapshot = {**acct.snapshot, "usd_chf_quote": {"bid": "0.50", "ask": "0.51", "observed_at": now_ms()}}
        command = db.get(m.Command, cmd["id"])
        command.payload = {**command.payload, "max_loss_usd": single_limit}
        rev = db.get(m.Revision, (q.plan_id, 1))
        rev.spec = {**rev.spec, "max_account_risk_usd": account_limit}
        bridge.receipt(db, acct, 1, s.Receipt(command_id=cmd["id"], state="succeeded", evidence={
            "broker_verified": True, "intent_hash": digest(command.payload), "order": order()}))
        assert command.state == "unknown"
        assert violation in command.result["protection_violations"]
