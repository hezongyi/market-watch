# ruff: noqa: F811 -- account_id is an imported pytest fixture
"""All-hours planning. The only terminal used by these tests is a synthetic fixture."""
from decimal import Decimal
from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import entry_preparation, entry_signal, inputs, management, service, templates
from alerts.trading import models as m
from alerts.trading import schemas as s
from pydantic import ValidationError
from sqlalchemy import select
from test_trading_entry_modes import account_id, pending_spec, start_deferred  # noqa: F401


def form():
    return dict(schema_version=2, title="周末入场", steps=[], expires_at=None, max_account_risk_usd="50",
                entry_draft_v1=dict(symbol="EURUSD", side="sell", mode="pending", timeframe="D1",
                    pendingKind="auto", compare="", onClose=False, offset=True, protectFill=False,
                    budget=True, showTp=False, target="1.07300", sl="", tp="", lots="0.1",
                    loss="10", spread="0.00030", deviation="0.00020", chase="0.3", multiplier="0.3",
                    atrPeriod="20", hours="168", days="30", points=[], rules=[]))


def query(acct, body, **kwargs):
    return s.SavePlan(account_id=acct.id, spec=body, expected_version=kwargs.pop("version",0),
                      idempotency_key=kwargs.pop("key","draft"), **kwargs)


def test_save_unresolved_without_bridge_and_reopen(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "quotes": {}, "instruments": [], "ea_online":False}
        q = query(acct,form())
        saved = service.idempotent(db, acct, q, service.save_plan)
        assert service.idempotent(db, acct, q, service.save_plan)["id"] == saved["id"]
        assert saved["spec"] == form()
        row = service.plan(db, acct, saved["id"])
        assert entry_preparation.review(db, acct, row)["issues"] == ["ENTRY_DRAFT_INCOMPLETE"]
        assert service.preview(db,acct,row)["issues"] == ["ENTRY_DRAFT_INCOMPLETE"]
        with pytest.raises(CapabilityError, match="草稿"):
            entry_preparation.approve(db, acct, s.ApprovePlan(account_id=acct.id,plan_id=row.id,
                digest=saved["digest"], version=1,idempotency_key="never"))
        management.tick(db,acct)
        assert not db.scalar(select(m.Command))
        assert not row.approved_version
        assert service.plan_page(db,acct)["plans"][0]["spec"]["entry_draft_v1"]["atrPeriod"]=="20"
        service.archive_plan(db,acct,row,1)
        assert row.state=="archived"


def test_invalid_editor_payload():
    for field,value in (("positions",{"x":"x"}),("steps",pending_spec()["steps"]),("entry_deadline",1234)):
        with pytest.raises(ValidationError):
            s.PlanSpec.model_validate({**form(),field:value})


def test_double_deadline_idempotent_and_offline(database, account_id):
    with database.begin() as db:
        acct=service.account(db,account_id)
        acct.snapshot={**acct.snapshot, "ea_online":False,"quotes":{},"split_pending_expiry_v1":True,
                       "pending_expiry_receipt_v1": True}
        old=service.save_plan(db,acct,query(acct,form()))
        q=query(acct,pending_spec(),plan_id=old["id"],version=1,key="resolved",
                entry_terms={"hours":168,"days":30})
        before=now_ms()
        saved=service.idempotent(db,acct,q,service.save_draft_plan)
        assert saved["id"]==old["id"] and saved["version"]==2
        cutoff=saved["spec"]["entry_deadline"]
        assert before <= cutoff-7*86400000 <= now_ms()
        assert saved["spec"]["expires_at"]-cutoff==30*86400000
        assert service.idempotent(db,acct,q,service.save_draft_plan)["spec"]==saved["spec"]
        approved=entry_preparation.approve(db,acct,s.ApprovePlan(account_id=acct.id,plan_id=saved["id"],
            version=2,digest=saved["digest"],idempotency_key="approve"))
        start_deferred(db,acct,approved)
        management.tick(db,acct)
        assert not db.scalar(select(m.Command))


def signal(n):
    return dict(timeframe="H4",direction="below",base="1.07300",multiplier="0.3",calendar="ny17",
                composite_id="source",revision_id="rev",offset_atr_period=n)


@pytest.mark.parametrize("period",[2,7,14,20,50,200])
def test_atr_period_roundtrip(period,monkeypatch):
    from alerts import fixed_indicators
    from alerts.config import settings
    q=s.PriceSignal(**signal(period))
    assert templates.entry_shape(SimpleNamespace(signal=q))["offset_atr_period"]==period
    monkeypatch.setattr(settings, "oms_compute_pairs", "")
    monkeypatch.setattr(fixed_indicators,"request",lambda db,page,spec,**kw:spec)
    assert inputs.atr_job(None, {}, 10, atr_period=period)["params"]["period"]==period
    assert Decimal(entry_signal.threshold("1.07300","below",{"tick_size":"0.00001"},
        atr="0.00201",multiplier=q.multiplier))==Decimal("1.07239")


def test_atr_version_compatibility():
    for n in (1,201,2.1,True,"7"):
        with pytest.raises(ValidationError):
            s.PriceSignal(**signal(n))
    with pytest.raises(ValidationError):
        s.PriceSignal(**{**signal(7),"timeframe":"M1"})
    with pytest.raises(ValidationError):
        s.PriceSignal(**{**signal(7),"composite_id":"mt4-btc:demo"})
    old=signal(14)
    del old["offset_atr_period"]
    assert "offset_atr_period" not in s.PriceSignal(**old).model_dump()


def test_reproduce_missing_atr_and_recover_editor(database,account_id,monkeypatch):
    def missing(*args,**kw):
        raise CapabilityError("ANALYSIS_INPUT_PENDING","missing closed candle")
    monkeypatch.setattr(entry_signal,"bind",missing)
    spec=pending_spec()
    spec["steps"][0]["condition"]=dict(kind="price_signal",source="price_signal_v1",signal=signal(20))
    spec["steps"][0]["intent"]["order_type"]="sell_stop"
    with database.begin() as db:
        acct=service.account(db,account_id)
        with pytest.raises(CapabilityError) as err, db.begin_nested():
            service.save_plan(db,acct,query(acct,spec))
        assert err.value.code=="ANALYSIS_INPUT_PENDING"
        result=service.save_plan(db,acct,query(acct,form()))
        assert result["spec"]["entry_draft_v1"]["target"]=="1.07300"
        assert not db.scalar(select(m.Command))


def test_editor_retains_preferences_and_old_summary(database, account_id):
    body = form()
    body["notify_ntfy"] = False
    body["entry_draft_v1"]["window_minutes"] = 17
    with database.begin() as db:
        acct = service.account(db, account_id)
        assert service.save_plan(db, acct, query(acct, body))["spec"] == body
    spec = pending_spec()
    source = signal(20)
    spec["steps"][0]["condition"] = {"signal": source}
    assert "ATR20" in entry_signal.summary(spec)["text"]
    del source["offset_atr_period"]
    assert "ATR" not in entry_signal.summary(spec)["text"]


def test_format_gate(database):
    from alerts import runtime_health
    from alerts.storage import Preference
    from alerts.trading import workflow_actions as workflow

    with database.begin() as db:
        owner = db.get(Preference, runtime_health.key("trading_management"))
        db.get(Preference, workflow.MINIMUM_FORMAT_KEY).value = {"minimum": 2}
        owner.value = {**owner.value, "checked_at": now_ms(), "watermark": {"workflow": 2}}
        db.flush()
        with pytest.raises(CapabilityError):
            workflow.require_format(db, 3)
        owner.value = {**owner.value, "watermark": {"workflow": 3}}
        db.flush()
        workflow.require_format(db, 3)
        assert db.get(Preference, workflow.MINIMUM_FORMAT_KEY).value["minimum"] == 3
        with pytest.raises(CapabilityError):
            workflow.require_format(db, 4)
        owner.value = {**owner.value, "watermark": {"workflow": 4}}
        db.flush()
        workflow.require_format(db, 4)
        assert db.get(Preference, workflow.MINIMUM_FORMAT_KEY).value["minimum"] == 4


@pytest.mark.parametrize("period", [2, 7, 14, 20, 50, 200])
@pytest.mark.parametrize("frame", ["H1", "H4", "D1"])
def test_wilder_full_origin(period, frame):
    from alerts.indicator_state import IndicatorState

    engine = IndicatorState({"name": "ATR", "params": {"period": period}})
    width = {"H1": 1, "H4": 4, "D1": 24}[frame] * 3600000
    expected = 0
    for i in range(260):
        distance = 1 + i % 11
        row = dict(start=i*width, end=(i+1)*width, complete=True, source_confirmed=True,
                   open=100, high=100+distance, low=100-distance, close=100, indicator_timeframe=frame)
        value = engine.step(row)["value"]
        if 0 < i <= period:
            expected += 2 * distance / period
        elif i > period:
            expected = (expected * (period - 1) + 2 * distance) / period
        if i >= period:
            assert value == pytest.approx(expected)


def test_closed_market_resumes_once(database, account_id, monkeypatch):
    from alerts.trading import entry_session

    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "split_pending_expiry_v1": True, "pending_expiry_receipt_v1": True}
        saved = service.save_plan(db, acct, query(acct, pending_spec()))
        approved = entry_preparation.approve(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=saved["id"],
            version=1, digest=saved["digest"], idempotency_key="approve"))
        start_deferred(db, acct, approved)
        monkeypatch.setattr(entry_session, "closed", lambda *args: True)
        management.tick(db, acct)
        assert not db.scalar(select(m.Command))
        monkeypatch.setattr(entry_session, "closed", lambda *args: False)
        acct.snapshot = {**acct.snapshot, "pending_expiry_receipt_v1": False}
        management.tick(db, acct)
        assert not db.scalar(select(m.Command))
        acct.snapshot = {**acct.snapshot, "pending_expiry_receipt_v1": True}
        management.tick(db, acct)
        management.tick(db, acct)
        assert len(list(db.scalars(select(m.Command)))) == 1


def test_http_editor_compatibility_and_replay(database, account_id):
    from alerts.trading.api import router
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    with database.begin() as db:
        db.add(m.Grant(account_id=account_id, agent_id="mobile-session", write=True))
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "quotes": {}, "ea_online": False}
        body = query(acct, form()).model_dump(mode="json", exclude_unset=True)
    app = FastAPI()
    app.include_router(router(lambda: "session"))
    client = TestClient(app, base_url="https://testserver")
    url = "/api/trading/plans"
    rejected = client.post(url, json=body)
    assert rejected.status_code == 409 and rejected.headers["X-Request-ID"]
    assert "CLIENT_UPDATE_REQUIRED" in rejected.text
    client.headers.update({"X-OMS-Entry-Editor": "1", "X-OMS-Entry": "2", "X-OMS-Exit": "2",
                           "X-OMS-Scale": "1", "X-OMS-Workflow": "1"})
    response = client.post(url, json=body)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert client.post(url, json=body).json()["id"] == plan["id"]
    lookup = client.post("/api/trading/requests/lookup", json=body).json()
    assert lookup["found"] and lookup["plan_id"] == plan["id"]
    invalid = {**body, "spec": {**form(), "steps": pending_spec()["steps"]}}
    assert client.post(url, json=invalid).status_code == 422


@pytest.mark.parametrize("kind", ["buy_stop", "sell_stop", "buy_limit", "sell_limit"])
@pytest.mark.parametrize("pips", [-1, 0, 2, 5, 6, 7])
def test_plain_pending_never_gains_gap_authority(kind, pips):
    target = Decimal("1.07300")
    up = kind in ("buy_stop", "sell_limit")
    price = target + Decimal("0.0001") * (pips if up else -pips)
    spread = Decimal("0.0003")
    bid = price - spread if kind.startswith("buy") else price
    at = now_ms()
    quote = dict(bid=str(bid), ask=str(bid + spread), observed_at=at)
    request = dict(order_type=kind, price=str(target))
    if pips < 0:
        entry_signal.check_pending_side(request, quote, at)
    else:
        with pytest.raises(CapabilityError) as err:
            entry_signal.check_pending_side(request, quote, at)
        assert err.value.code == "ENTRY_LEVEL_PASSED"
    assert request == dict(order_type=kind, price=str(target))


def test_offset_proof_is_stable_across_append_but_rejects_revisions(monkeypatch):
    sample = dict(bar=dict(start=1, end=2, high="1.2", low="1", close="1.1"),
                  algorithm="wilder", run_id="run-a", input_revision=7, run_input_revision=6,
                  history_revision=1, atr="0.002")
    proof = entry_signal.offset_evidence(sample, 20)
    assert proof["input_revision"] == 6
    frozen = s.FrozenOffset(start=1, atr="0.002", history_revision="1", evidence=proof)
    source = s.PriceSignal(**signal(20), reference=frozen)
    newer = dict(sample, run_id="run-b", input_revision=10, run_input_revision=9)
    monkeypatch.setattr(inputs, "candle_capture_bar", lambda *args, **kwargs: newer)
    entry_signal.verify_offset(None, source, 10)
    for key, changed in (("algorithm", "changed"), ("history_revision", 8),
                         ("bar", dict(sample["bar"], high="1.3")), ("atr", "0.003")):
        newer[key] = changed
        with pytest.raises(CapabilityError) as err:
            entry_signal.verify_offset(None, source, 10)
        assert err.value.code == "SOURCE_BINDING_CHANGED"
        newer[key] = sample[key]


@pytest.mark.parametrize("payload", [
    {"rules": [{"action": "all", "command_id": "untrusted"}]},
    {"rules": [{"action": "stop", "managed_exit": {"approved": True}}]},
    {"scale": {"policy": {"once": {"approval": "never"}}}},
    {"recipe": {"body": {"slots": [], "steps": [{"intent": {"command": {}}, "condition": {}}]}}},
])
def test_editor_rejects_unexpected_nested_keys(payload):
    body = form()
    body["entry_draft_v1"].update(payload)
    with pytest.raises(ValidationError):
        s.PlanSpec.model_validate(body)


def test_market_wait_reasons_do_not_change_approval(database, account_id, monkeypatch):
    from alerts.trading import entry_session

    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**acct.snapshot, "split_pending_expiry_v1": True, "pending_expiry_receipt_v1": True}
        saved = service.save_plan(db, acct, query(acct, pending_spec()))
        row = service.plan(db, acct, saved["id"])
        for expected, closed, ask, age in [("MARKET_CLOSED", True, "1.1", 0),
                                          ("QUOTE_STALE", False, "1.1", 60000),
                                          ("SPREAD_LIMIT", False, "1.12", 0),
                                          (None, False, "1.10001", 0)]:
            monkeypatch.setattr(entry_session, "closed", lambda *args, value=closed: value)
            quote = dict(bid="1.1", ask=ask, observed_at=now_ms()-age)
            acct.snapshot = {**acct.snapshot, "quotes": {"EURUSD": quote}}
            reviewed = entry_preparation.review(db, acct, row)
            assert reviewed["can_approve"], reviewed["issues"]
            if expected:
                assert reviewed["waiting"][0] == expected
            else:
                assert not set(reviewed["waiting"]) & {"MARKET_CLOSED", "SPREAD_LIMIT", "QUOTE_STALE"}
        assert not db.scalar(select(m.Command))


def test_stale_snapshot_review_does_not_claim_available_capacity(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.observed_at = now_ms() - 86400000
        acct.snapshot = {**acct.snapshot, "split_pending_expiry_v1": True, "pending_expiry_receipt_v1": True}
        saved = service.save_plan(db, acct, query(acct, pending_spec()))
        row = service.plan(db, acct, saved["id"])
        result = entry_preparation.review(db, acct, row)
        assert result["can_approve"] and not result["issues"]
        assert result["steps"][0]["estimate_basis"] == "ACCOUNT_RISK_UNKNOWN"
        assert "available" not in result["steps"][0]


def test_incomplete_duration_can_be_saved_but_not_approved():
    body = form()
    body["entry_draft_v1"]["days"] = ""
    assert not s.PlanSpec.model_validate(body).steps
    for extra in ({"recipe": {"name": {}, "body": {"slots": [], "steps": []}}},
                  {"scale": {"policy": {"daily": "limit"}}}):
        body["entry_draft_v1"] = {**form()["entry_draft_v1"], **extra}
        with pytest.raises(ValidationError):
            s.PlanSpec.model_validate(body)
