"""MW-v2.14.0-OMS-WATCH. All orders here use the isolated mock terminal."""
import pytest
from alerts.capabilities.context import CapabilityError
from alerts.config import settings
from alerts.trading import models as m, schemas, service, touch, workflow
from test_trading_entry_modes import account_id as account_id
from test_trading_entry_modes import prepare_deferred, start_deferred
from test_trading_management import roundtrip
from test_trading_touch_execution import broker as broker
from test_trading_touch_execution import fill, spec, tick
from test_trading_trend_pending import rolling_spec


def trend(kind):
    body = rolling_spec(kind)
    body.pop("entry_deadline")
    body.update(entry_policy=dict(mode="touch_v1", parts=3), expires_at=None,
                management_end="until_flat", notify_ntfy=True)
    body["steps"] = body["steps"][:1]
    step = body["steps"][0]
    step["condition"]["signal"].pop("multiplier")
    step["intent"].update(lots="0.05", price="1.06800")
    if kind == "sell_stop":
        step["intent"].update(sl="1.07100", tp="1.06000")
    return body


@pytest.mark.parametrize("kind", ["buy_stop", "sell_stop"])
def test_watch_admission(database, account_id, broker, monkeypatch, kind):
    with database.begin() as db:
        acct = service.account(db, account_id)
        old = schemas.PlanSpec.model_validate(spec())
        touch.admit(acct, old)
        monkeypatch.setattr(settings, "oms_watch_accounts", frozenset({acct.id}))
        with pytest.raises(CapabilityError, match="趋势线"):
            touch.admit(acct, old)
        body = trend(kind)
        touch.admit(acct, schemas.PlanSpec.model_validate(body))
        signal = body["steps"][0]["condition"]["signal"]
        signal["multiplier"] = "0.3"
        with pytest.raises(CapabilityError):
            touch.admit(acct, schemas.PlanSpec.model_validate(body))
        signal.pop("multiplier")
        guard = rolling_spec(kind)["steps"][1]
        guard["condition"] = dict(kind="at_or_above" if kind=="buy_stop" else "at_or_below",
                                  threshold="1.07000" if kind=="buy_stop" else "1.06400", source="mt4_exit_v1")
        body["steps"].append(guard)
        touch.admit(acct, schemas.PlanSpec.model_validate(body))
        guard["condition"]["threshold"] = "1.19" if kind=="buy_stop" else "1.01"
        with pytest.raises(CapabilityError):
            touch.admit(acct, schemas.PlanSpec.model_validate(body))


def test_verified_stops_after_quote_gap(database, account_id, broker):
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_deferred(db, acct, spec())
        start_deferred(db, acct, draft)
    for _ in range(3):
        tick(database, account_id)
        roundtrip(database, account_id, broker)
    for i in range(3):
        fill(database, account_id, broker, i)
        tick(database, account_id)
    with database.begin() as db:
        acct = service.account(db, account_id)
        row = db.get(m.ConditionState, (draft["id"], 1, "entry"))
        row.evidence = dict(row.evidence, status="needs_review", reason="CAPTURE_EVIDENCE_GAP")
        db.flush()
        def view():
            return workflow.read(db, acct)[0]["workflow"]
        assert view()["phase"] == "fixed_stop"
        assert len(view()["watch_orders"]) == 3
        assert row.evidence["reason"] == "CAPTURE_EVIDENCE_GAP"
        row.evidence = dict(row.evidence, reason="TICKET_CONFLICT")
        db.flush()
        assert view()["phase"] == "reconcile"
        row.evidence = dict(row.evidence, reason="CAPTURE_EVIDENCE_GAP")
        acct.snapshot["orders"][1]["sl"] = "0"
        db.flush()
        assert view()["group"] == "processing"


def test_preview_includes_each_minimum_fee(monkeypatch):
    from decimal import Decimal
    from types import SimpleNamespace
    from alerts.config import TicketTerms
    from alerts.storage import now_ms
    from alerts.trading import candle_stop
    from test_trading_commands import snapshot
    from test_trading_candle_initial import POLICY

    snap = snapshot()
    acct = SimpleNamespace(id="demo", snapshot=snap.model_dump(), identity=snap.identity.model_dump())
    monkeypatch.setattr(settings, "oms_ticket_terms",
                        {"demo": TicketTerms(order_limit=4, minimum_fee={"EURUSD": "2"})})
    q = schemas.StopPreview(account_id="demo", symbol="EURUSD", revision_id="R", side="sell",
        initial_stop_v1=POLICY, sizing=dict(price="1.06700", lots="0.03", max_loss_usd="25",
        max_account_risk_usd="50", max_deviation="0.00020", market=False, dynamic=False,
        parts=3, rule_version="v1"))
    def preview():
        return candle_stop.preview_budget(acct, q, dict(sl="1.07152"), now_ms())
    assert Decimal(preview()["budget"]["worst_risk"]) == Decimal("19.56")
    q.sizing.max_loss_usd = "16"
    assert preview()["budget_reason"] == "RISK_LIMIT"
    q.sizing.parts = 1
    assert Decimal(preview()["budget"]["worst_risk"]) == Decimal("15.56")
