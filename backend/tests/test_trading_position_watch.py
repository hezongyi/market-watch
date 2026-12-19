from decimal import Decimal

import pytest
from alerts.storage import now_ms
from alerts.trading import management, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.domain import order_hash
from test_trading_commands import account_id  # noqa: F401


@pytest.fixture
def watching(database, account_id):  # noqa: F811
    with database.begin() as db:
        acct = service.account(db, account_id)
        order = dict(ticket="81", status="position", symbol="EURUSD", order_type="sell",
                     open_price="1.10110", sl="1.10210", lots="0.10", tp="0", broker_time="native")
        acct.snapshot = {**acct.snapshot, "orders": [order]}
        base = dict(position_step="holding", symbol="EURUSD", rule_version="v1", max_spread="0.00030",
                    max_deviation="0.00020", max_loss_usd="100")
        steps = [
            dict(id="be", condition=dict(kind="at_or_above", source="mt4_r_v1", threshold="1"),
                 intent=dict(**base, action="modify", sl_policy="entry_break_even_v1")),
            dict(id="reduce", condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.10010"),
                 intent=dict(**base, action="close", original_fraction="0.5")),
            dict(id="exit", condition=dict(kind="at_or_above", source="mt4_r_v1", threshold="2"),
                 intent=dict(**base, action="close", close_remaining=True))]
        draft = s.SavePlan(account_id=acct.id, expected_version=0, idempotency_key="draft", spec=dict(
            title="Protect", expires_at=now_ms()+86400000, max_account_risk_usd="100",
            attached=dict(ticket="81", symbol="EURUSD", expected_order_hash=order_hash(order)), steps=steps))
        row = service.save_plan(db, acct, draft)
        args = dict(account_id=acct.id, plan_id=row["id"], version=1, idempotency_key="review")
        service.approve_plan(db, acct, s.ApprovePlan(**args, digest=row["digest"]))
        service.control_plan(db, acct, s.ControlPlan(**args, control="activate"))
        yield db, acct, db.get(m.Plan, row["id"]), order, draft


def test_attached_break_even_then_price_reduction_and_original_r(watching):
    db, acct, plan, order, draft = watching
    management.tick(db, acct)
    be = db.query(m.Command).one()
    assert be.payload["sl"] == order["open_price"]
    protected = {**order, "sl": be.payload["sl"]}
    be.state, be.result = "succeeded", {"order": protected}
    acct.snapshot = {**acct.snapshot, "orders": [protected]}
    management.tick(db, acct)
    reduce = db.query(m.Command).filter_by(state="accepted").one()
    assert Decimal(reduce.payload["lots"]) == Decimal("0.05")
    rest = {**protected, "ticket": "92", "lots": "0.05"}
    reduce.state, reduce.result = "succeeded", {"remaining_ticket": "92", "remaining_order": rest,
                                              "closed_lots": "0.05"}
    acct.snapshot = {**acct.snapshot, "orders": [rest]}
    management.tick(db, acct)
    assert db.query(m.Command).count() == 2
    acct.snapshot["quotes"]["EURUSD"].update(bid="1.099", ask="1.0991")
    management.tick(db, acct)
    close = db.query(m.Command).filter_by(state="accepted").one()
    assert (close.payload["ticket"], close.payload["lots"]) == ("92", "0.05")
    close.state, close.result = "succeeded", {"closed_lots": "0.05"}
    acct.snapshot = {**acct.snapshot, "orders": []}
    management.tick(db, acct)
    assert plan.state == "completed"


def test_conflict_and_missing_stop(watching):
    db, acct, plan, order, draft = watching
    another = service.save_plan(db, acct, draft)
    assert "MANAGEMENT_CONFLICT" in service.preview(db, acct, db.get(m.Plan, another["id"]))["issues"]
    acct.snapshot = {**acct.snapshot, "orders": [{**order, "sl": "0"}]}
    management.tick(db, acct)
    assert plan.state == "stopped"
    assert db.query(m.Command).count() == 0


def test_external_attachment_has_owner_before_first_command(watching):
    from alerts.capabilities.context import CapabilityError

    db, acct, plan, order, _ = watching
    state = service.state(db, acct)
    item = state["snapshot"]["orders"][0]["position"]
    assert item["manager_plan_id"] == plan.id and item["source_plan_id"] is None
    assert item["generation"] == 1
    with pytest.raises(CapabilityError) as err:
        service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=plan.id, version=1,
            idempotency_key="archive", control="archive"))
    assert err.value.code == "PLAN_HAS_EXPOSURE"
    assert db.query(m.Command).count() == 0


@pytest.mark.parametrize("reused", [False, True])
def test_activate_legacy_approval_uses_frozen_opening(watching, reused):
    from alerts.capabilities.context import CapabilityError
    from alerts.trading.domain import digest

    db, acct, plan, order, _ = watching
    plan.state = "approved"
    revision = db.get(m.Revision, (plan.id, 1))
    revision.spec = {**revision.spec,
                     "attached": {**revision.spec["attached"], "expected_order_hash": order_hash(order, legacy=True)}}
    revision.digest = digest(revision.spec)
    if reused:
        acct.snapshot = {**acct.snapshot, "orders":[dict(order, open_time="different-opening")]}
    q = s.ControlPlan(account_id=acct.id, plan_id=plan.id, version=1, control="activate", idempotency_key="legacy")
    if reused:
        with pytest.raises(CapabilityError) as err:
            service.control_plan(db, acct, q)
        assert err.value.code == "TICKET_CONFLICT"
    else:
        assert service.control_plan(db, acct, q)["state"] == "active"
