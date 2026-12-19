"""Exercise every nonempty selection through approval, worker and broker receipt."""
from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import initial, management, service
from alerts.trading import models as m
from sqlalchemy import select
from test_trading_commands import account_id as demo_account
from test_trading_commands import snapshot
from test_trading_handoff import handoff, prepare
from test_trading_management import roundtrip
from test_trading_revisions import quote, spec, steps

from adapters.mt4.agent.mock import MockTerminal

account_id=demo_account


@pytest.mark.parametrize("mask",range(1,17))
def test_all_module_combinations(database,account_id,tmp_path,mask):
    group=mask==16
    if group:
        mask=15
    terminal=MockTerminal(tmp_path/"demo.db",snapshot().model_dump())
    prior=None if mask&1 else handoff(database,account_id,terminal)[1]
    rules=steps()
    rules[2]["intent"]=dict(rules[2]["intent"],price="1.09600",lots="0.05",sl="1.09800",max_loss_usd="15")
    rules[2]["condition"]=dict(kind="at_or_below",source="mt4_exit_v1",threshold="1.09610")
    rules[1]["intent"].pop("sl_policy")
    rules[1]["intent"]["sl"]="1.09900"
    if group:
        exit_step=rules[3]
        exit_step.pop("after")
        exit_step.update(trigger="entry",targets=["entry","add"])
        exit_step["intent"].pop("original_fraction")
        exit_step["intent"]["close_remaining"]=True
    body=dict(spec(),schema_version=2,steps=[s for i,s in enumerate(rules) if mask&(1<<i)])
    if mask&4:
        body.update(max_adds=1,group_budget_usd="60",add_deadline=body["expires_at"])
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.10010")
        if prior:
            pos=db.scalar(select(m.Position))
            body["positions"]={"entry":pos.id}
            for step in body["steps"]:
                step.pop("after",None)
        request=prepare(db,acct,body,pid=prior.plan_id if prior else None,version=1 if prior else 0)
        if not prior:
            with pytest.raises(CapabilityError) as error:
                service.apply_plan(db,acct,request)
            assert error.value.code=="REVIEW_REQUIRED"
            request=request.model_copy(update={"confirm_entry":True})
        request=request.model_copy(update={"idempotency_key":"matrix-apply"})
        result=service.idempotent(db,acct,request,service.apply_plan)
        assert result==service.idempotent(db,acct,request,service.apply_plan)
    for idx,ask in enumerate(["1.10010","1.09700","1.09610","1.09400"]):
        if not mask&(1<<idx):
            continue
        with database.begin() as db:
            acct=service.account(db,account_id)
            quote(acct,ask)
            management.tick(db,acct)
        frame,_=roundtrip(database,account_id,terminal)
        if group and idx==3:
            with database.begin() as db:
                acct=service.account(db,account_id)
                quote(acct,ask)
                management.tick(db,acct)
            last,_=roundtrip(database,account_id,terminal)
            assert last["payload"]["action"]=="close"
            assert not terminal.snapshot()["orders"]
        assert frame["payload"]["action"]==["open","modify","open","close"][idx]
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.09400")
        management.tick(db,acct)
        sent=list(db.scalars(select(m.Command).where(m.Command.plan_id==request.plan_id,
            m.Command.version==request.version)))
        assert len(sent)==mask.bit_count()+int(group)
        assert all(c.state=="succeeded" for c in sent)
        assert all(Decimal(o["sl"])>0 for o in terminal.snapshot()["orders"])
    terminal.close()


@pytest.mark.parametrize("issue",["QUOTE_STALE","MARGIN_LIMIT","GROUP_RISK_LIMIT","ADD_CONFIGURATION","LOT_STEP"])
def test_reject_invalid_initial_review(database,account_id,issue):
    from alerts.trading.schemas import SavePlan

    entry,_,add,_=steps()
    add["intent"]=dict(add["intent"],price="1.09600",sl="1.09800")
    body=dict(spec(),schema_version=2,steps=[entry,add],max_adds=1,group_budget_usd="60")
    body["add_deadline"]=body["expires_at"]
    if issue=="GROUP_RISK_LIMIT":
        body["group_budget_usd"]="20"
    if issue=="ADD_CONFIGURATION":
        add["intent"]["order_type"]="buy"
    if issue=="LOT_STEP":
        add["intent"]["lots"]="0.001"
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.10010")
        if issue=="QUOTE_STALE":
            acct.snapshot["quotes"]["EURUSD"]["observed_at"]=1
        if issue=="MARGIN_LIMIT":
            acct.snapshot["free_margin"]="1"
        draft=service.save_plan(db,acct,SavePlan(account_id=account_id,expected_version=0,
            idempotency_key="test-review",spec=body))
        check=service.preview(db,acct,db.get(m.Plan,draft["id"]))
        assert check["issues"]==[issue]
        assert not check.get("review_digest")
        assert not db.scalar(select(m.Command.id))


def test_entry_registration_rolls_back_on_failure(database,account_id,monkeypatch):
    from pydantic import ValidationError

    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.10010")
        request=prepare(db,acct,dict(spec(),schema_version=2,steps=steps()[:1]))
        with pytest.raises(ValidationError):
            type(request).model_validate(dict(request.model_dump(),confirm_entry="true"))

    def unavailable(*args):
        raise RuntimeError("registration failed")

    monkeypatch.setattr(service,"submit_command",unavailable)
    with pytest.raises(RuntimeError,match="registration failed"), database.begin() as db:
        service.apply_plan(db,service.account(db,account_id),request.model_copy(update={"confirm_entry":True}))
    with database.begin() as db:
        plan=db.get(m.Plan,request.plan_id)
        assert plan.state=="draft" and not plan.approved_version
        assert not db.get(m.Revision,(plan.id,plan.version)).approved_at
        assert not db.scalar(select(m.Command.id))


@pytest.mark.parametrize(("side", "stop", "take_profit", "new_price", "new_stop", "new_tp"), [
    ("buy", "1.09000", "1.12000", "1.10210", "1.09200", "1.12200"),
    ("sell", "1.11000", "1.08000", "1.10200", "1.11190", "1.08190"),
])
def test_refresh_entry_keeps_protection_distance_without_dispatch(database, account_id,
        side, stop, take_profit, new_price, new_stop, new_tp):
    from alerts.trading.schemas import ApplyPlan, RefreshEntry, SavePlan
    from test_trading_commands import intent

    with database.begin() as db:
        acct = service.account(db, account_id)
        first, guard = steps()[:2]
        first["intent"] = intent(order_type=side, sl=stop, tp=take_profit)
        old = service.save_plan(db, acct, SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="new-draft", spec=dict(spec(), schema_version=2, steps=[first, guard])))
        quote(acct, "1.10210")
        row = db.get(m.Plan, old["id"])
        assert service.preview(db, acct, row)["issues"] == ["DEVIATION_LIMIT"]
        request = RefreshEntry(account_id=acct.id, plan_id=row.id, version=1, idempotency_key="refresh")
        updated = service.idempotent(db, acct, request, initial.refresh_entry_quote)
        assert updated == service.idempotent(db, acct, request, initial.refresh_entry_quote)
        assert updated["version"] == 2 and updated["state"] == "draft" and updated["approved_version"] is None
        revised = updated["spec"]["steps"][0]["intent"]
        assert [Decimal(revised[k]) for k in ("price", "sl", "tp")] == list(map(Decimal, (new_price, new_stop, new_tp)))
        assert {k:v for k,v in revised.items() if k not in ("price", "sl", "tp")} == {
            k:v for k,v in old["spec"]["steps"][0]["intent"].items() if k not in ("price", "sl", "tp")}
        assert updated["spec"]["steps"][1:] == old["spec"]["steps"][1:]
        assert updated["spec"]["expires_at"] == old["spec"]["expires_at"]
        assert db.get(m.Revision, (row.id, 1)).digest == old["digest"]
        assert not db.scalar(select(m.Command.id))
        review = service.preview(db, acct, row)
        assert not review["issues"]
        with pytest.raises(CapabilityError, match="计划已更新"):
            initial.refresh_entry_quote(db, acct, request)
        service.apply_plan(db, acct, ApplyPlan(account_id=acct.id, plan_id=row.id,
            version=updated["version"], approved_version=0, digest=updated["digest"],
            review_digest=review["review_digest"], confirm_entry=True, idempotency_key="confirm-refreshed-entry"))
        with pytest.raises(CapabilityError, match="仅可更新"):
            initial.refresh_entry_quote(db, acct, request.model_copy(update={"version": 2}))

def test_initial_group_budget_rechecked_before_dispatch(database,account_id):
    from alerts.trading import bridge

    first,_,add,_=steps()
    add["intent"]=dict(add["intent"],price="1.09600",sl="1.09800")
    body=dict(spec(),schema_version=2,steps=[first,add],max_adds=1,group_budget_usd="33")
    body["add_deadline"]=body["expires_at"]
    with database.begin() as db:
        acct=service.account(db,account_id)
        quote(acct,"1.10010")
        q=prepare(db,acct,body)
        service.apply_plan(db,acct,q.model_copy(update={"confirm_entry":True}))
        cmd=db.scalar(select(m.Command))
        assert Decimal(cmd.payload["max_loss_usd"])==33
        acct.snapshot["instruments"][0]["tick_value"]="1.2"
        assert not bridge.dispatch(db,acct,1)
        assert cmd.state=="rejected" and cmd.result["code"]=="GROUP_RISK_LIMIT"
