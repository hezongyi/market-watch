"""Reusable trading recipes contain no account-specific broker authority."""
import json
import time

import pytest
from alerts.api import digest
from alerts.capabilities.actions import build_registry
from alerts.capabilities.context import CallContext, CapabilityError
from alerts.mcp.adapter import write_operation
from alerts.trading import models as m
from sqlalchemy import select
from test_trading_handoff import external_order, external_spec
from test_trading_mcp import trading_client as session_client

trading_client = session_client


def test_template_revision_redaction_rebind_and_archive(trading_client,database):
    client,aid=trading_client
    client.cookies.set("session","browser")
    headers={"X-CSRF-Token":"csrf"}
    ctx=CallContext("test-assistant",digest("assistant"),frozenset({"trading:read","trading:write"}),
                    "test",time.monotonic()+60)
    registry=build_registry()
    orders=[external_order("778899"),external_order("886688")]
    with database.begin() as db:
        acct=db.get(m.Account,aid)
        acct.snapshot={**acct.snapshot,"orders":orders}
    plan=client.post("/api/trading/plans",headers=headers,json=dict(account_id=aid,expected_version=0,
        idempotency_key="source",spec=external_spec(orders[:1]))).json()
    recipe=dict(account_id=aid,expected_version=0,source_plan_id=plan["id"],source_version=1,
                modules=["protection"],name="按 R 保本",idempotency_key="template")
    save=registry.resolve("trading_save_template",ctx.scopes)
    q=save.input_model.model_validate(recipe)
    saved=write_operation(ctx,save,q)
    assert saved==write_operation(ctx,save,q)
    assert saved["author"]=="test-assistant"
    body=json.dumps(saved["body"])
    for forbidden in ["778899",plan["id"],"expected_order_hash","max_loss_usd","1.10300",str(plan["spec"]["expires_at"]),"rule_id",aid]:
        assert forbidden not in body
    recipe_id=saved["template_id"]
    assert saved["body"]["steps"][0]["condition"]["threshold"]=="1"
    assert client.get("/api/trading/templates",params=dict(account_id=aid)).json()["items"]==[saved]
    version=dict(template_id=recipe_id,version=1)
    draft=dict(account_id=aid,expected_version=0,idempotency_key="reuse",
               spec=dict(external_spec(orders[1:]),template_source=version))
    copied=client.post("/api/trading/plans",json=draft,headers=headers)
    assert copied.status_code==200,copied.text
    result=copied.json()
    assert result["spec"]["steps"][0]["rule_id"]!=plan["spec"]["steps"][0]["rule_id"]
    assert result["spec"]["template_source"]==version
    update=dict(recipe,template_id=recipe_id,expected_version=1,idempotency_key="revise",name="新名称")
    assert client.post("/api/trading/templates",json=update).status_code==403
    assert client.post("/api/trading/templates",json=update,headers=headers).json()["version"]==2
    assert client.post("/api/trading/templates",json=dict(update,idempotency_key="stale"),headers=headers).status_code==409
    archive=dict(account_id=aid,template_id=recipe_id,expected_version=2,archive=True,idempotency_key="archive")
    assert client.post("/api/trading/templates",json=archive,headers=headers).json()["archived"]
    assert not client.get("/api/trading/templates",params=dict(account_id=aid)).json()["items"]
    assert client.get("/api/trading/templates",params=dict(account_id=aid,**version)).json()["items"]==[saved]
    assert client.post("/api/trading/plans",json=dict(draft,idempotency_key="later"),headers=headers).status_code==409
    original=client.get("/api/trading/plans/"+result["id"],params=dict(account_id=aid)).json()
    assert original["digest"]==result["digest"] and original["spec"]==result["spec"]
    assert not original["approved_version"]
    with database.begin() as db:
        assert not db.scalar(select(m.Command))
        db.delete(db.get(m.Grant,("test-assistant",aid)))
    with pytest.raises(CapabilityError):
        write_operation(ctx,save,q)


def test_recipe_modules_slots_and_missing_dependency():
    from alerts.trading.schemas import PlanSpec
    from alerts.trading.templates import recipe
    from test_trading_revisions import spec, steps

    body=dict(spec(),schema_version=2,steps=steps())
    single=recipe(PlanSpec.model_validate(body),["exit"])
    assert single["slots"]==["holding1"]
    assert single["steps"][0]["dependency"]=="holding1"
    assert single["steps"][0]["intent"]["original_fraction"]=="0.5"
    all_rules=recipe(PlanSpec.model_validate(body),[])
    assert not all_rules["slots"]
    assert all_rules["steps"][1]["after"]=="rule1"
    assert all_rules["steps"][2]["trigger"]=="rule1"
    assert "price" in all_rules["required"] and "sl" in all_rules["required"]
    assert not {"price","sl","lots","symbol","rule_version"} & all_rules["steps"][0]["intent"].keys()
    assert all_rules["steps"][3]["intent"]["position_step"]=="rule1"


def test_block_missing_or_duplicated_template_actions(trading_client):
    client,aid=trading_client
    client.cookies.set("session","browser")
    headers={"X-CSRF-Token":"csrf"}
    orders=[external_order("100"),external_order("101")]
    original=external_spec(orders)
    def propose(key,body):
        return client.post("/api/trading/plans",headers=headers,
            json=dict(account_id=aid,expected_version=0,idempotency_key=key,spec=body))

    plan=propose("two",original).json()
    saved=client.post("/api/trading/templates",headers=headers,json=dict(account_id=aid,
        source_plan_id=plan["id"],source_version=1,expected_version=0,name="two",idempotency_key="save")).json()
    ref={"template_id":saved["template_id"],"version":1}
    incomplete=dict(external_spec(orders[:1]),template_source=ref)
    assert propose("one",incomplete).status_code==409
    duplicated=dict(original,template_source=ref)
    duplicated["steps"][1]["intent"]["position_step"]="p0"
    assert propose("duplicate",duplicated).status_code==409


def test_rebind_rejects_merged_slots_and_broken_dependency():
    from alerts.trading.schemas import PlanSpec
    from alerts.trading.templates import recipe, verify_instance
    from test_trading_revisions import spec, steps

    original=PlanSpec.model_validate(external_spec([external_order("110"),external_order("111")]))
    body=recipe(original,[])
    original.steps[1].intent.position_step="p0"
    original.steps[1].condition.threshold="2"
    with pytest.raises(CapabilityError,match="占位符"):
        verify_instance(body,original.steps)
    whole=PlanSpec.model_validate(dict(spec(),schema_version=2,steps=steps()))
    body=recipe(whole,[])
    verify_instance(body,whole.steps)
    whole.steps[1].after=None
    with pytest.raises(CapabilityError,match="前置"):
        verify_instance(body,whole.steps)


@pytest.mark.parametrize("field,value",[("order_type","buy"),("sizing","risk_budget_usd_v1"),
                                         ("requires_break_even",True),("priority",5)])
def test_rebind_cannot_change_action_semantics(field,value):
    from alerts.trading.schemas import PlanSpec
    from alerts.trading.templates import recipe, verify_instance
    from test_trading_revisions import spec, steps

    whole=PlanSpec.model_validate(dict(spec(),schema_version=2,steps=steps()))
    body=recipe(whole,[])
    add=whole.steps[2]
    setattr(add if field in {"requires_break_even","priority"} else add.intent,field,value)
    with pytest.raises(CapabilityError,match="动作"):
        verify_instance(body,whole.steps)
