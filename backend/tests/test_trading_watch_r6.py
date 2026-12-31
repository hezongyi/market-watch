"""MW-v2.14.0-OMS-WATCH. All orders here use the isolated mock terminal."""
import pytest
from alerts.capabilities.context import CapabilityError
from alerts.config import settings
from alerts.trading import models as m
from alerts.trading import schemas, service, touch, workflow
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
        from alerts.storage import Preference, now_ms
        from alerts.trading import workflow_issues

        pid = draft["id"]
        inspected = db.get(Preference, f"supervision:{pid}:1").value["last_evaluated_at"]
        gap = dict(version=1, id="gap", reason="CAPTURE_EVIDENCE_GAP", since=inspected-10000)
        db.merge(Preference(key="oms.watch_gaps."+acct.id, value={pid: gap}))
        db.flush()
        assert view()["phase"] == "gap_review"
        stored = db.get(Preference, "oms.watch_gaps."+acct.id)
        stored.value = {pid: dict(gap, recovered_at=inspected-1)}
        db.flush()
        assert view()["phase"] == "fixed_stop"
        workflow_issues.scan(db, acct, now_ms())
        db.flush()
        assert pid not in stored.value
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
    from test_trading_candle_initial import POLICY
    from test_trading_commands import snapshot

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


@pytest.mark.parametrize("frame", ["H1", "H4", "D1"])
@pytest.mark.parametrize("buy", [True, False])
@pytest.mark.parametrize("be,tp", [(False, False), (False, True), (True, False), (True, True)])
def test_watch_signed_entry(database, account_id, broker, monkeypatch, frame, buy, be, tp):
    from types import SimpleNamespace

    from alerts.trading import (
        entry_preparation,
        entry_signal,
        managed_exit,
        trend_pending,
        workflow_actions,
    )

    for flag in ("oms_watch_accounts", "oms_trend_pending_accounts"):
        monkeypatch.setattr(settings, flag, frozenset({account_id}))
    monkeypatch.setattr(entry_signal, "bind", lambda *a, **kw: None)
    monkeypatch.setattr(managed_exit, "verify_plan_trends", lambda *a, **kw: None)
    monkeypatch.setattr(entry_signal, "verify_source", lambda *a: {"bid": "1.10000"})
    line = {"price": "1.10200" if buy else "1.09800", "reference_end": 1}
    monkeypatch.setattr(trend_pending, "projection", lambda *a: line.copy())
    body = trend("buy_stop" if buy else "sell_stop")
    first = body["steps"][0]
    first["condition"]["signal"]["timeframe"] = frame
    first["intent"].update(price=line["price"], sl="1.10000", tp="1.10800" if buy else "1.09200",
                           max_loss_usd="40")
    if not tp:
        first["intent"].pop("tp")
    if be:
        common = {key: first["intent"][key] for key in (
            "symbol", "rule_version", "max_loss_usd", "max_spread", "max_deviation"
        )}
        body["steps"].append(dict(
            id="protect", module="protection", after=first["id"],
            condition=dict(kind="at_or_above" if buy else "at_or_below", source="mt4_exit_v1",
                           threshold="1.10400" if buy else "1.09600"),
            intent=dict(**common, action="modify", position_step=first["id"],
                        sl_policy="entry_break_even_v1"),
        ))
    ctx = SimpleNamespace(session="isolated", workflow=True)
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = service.save_plan(db, acct, schemas.SavePlan(account_id=account_id, expected_version=0,
            idempotency_key="draft", spec=body))
        row = db.get(m.Plan, draft["id"])
        request = dict(account_id=account_id, plan_id=row.id, version=1, digest=draft["digest"],
                       idempotency_key="review")
        def preview():
            review = workflow_actions.preview(db, acct, row, ctx)
            assert not review["issues"], review["issues"]
            auth = review["activation"]
            return schemas.ApproveAndStart(**request, token=auth["token"], expires=auth["expires"])
        q = preview()
        quote = acct.snapshot["quotes"]["EURUSD"]
        stamp = quote["observed_at"]
        quote["observed_at"] -= 60000
        assert "REVIEW_CHANGED" in workflow_actions.preview(db, acct, row, ctx)["issues"]
        quote["observed_at"] = stamp
        line["reference_end"] = 2
        with pytest.raises(CapabilityError, match="重新审阅"):
            workflow_actions.start(db, acct, q, ctx)
        with pytest.raises(CapabilityError, match="重新审阅"):
            entry_preparation.approve(db, acct, schemas.ApprovePlan(**request), ctx=ctx)
        assert not db.query(m.Command).count()
        workflow_actions.start(db, acct, preview(), ctx)
    for expected in ("0.01", "0.02", "0.02"):
        tick(database, account_id)
        command, _ = roundtrip(database, account_id, broker)
        terms = command["payload"]
        assert terms["lots"] == expected and terms["gtc"] and terms["sl"]
        assert float(terms.get("tp") or 0) == float(first["intent"].get("tp") or 0)
    def verify_notice(reason):
        from alerts.storage import now_ms
        from alerts.trading.workflow_issues import touch_fill_notices
        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = workflow.read(db, acct)[0]
            for _ in range(2):
                touch_fill_notices(db, acct, plan["workflow"], {plan["id"]: plan["approved_spec"]}, now_ms())
            db.flush()
            assert sum(e.payload.get("reason") == reason for e in db.query(m.Event)) == 1
            assert service.watch_health(db, acct)["notifications"]
    verify_notice("touch_placed")
    fill(database, account_id, broker, 1)
    tick(database, account_id)
    verify_notice("touch_partial")
    with database.begin() as db:
        wf = workflow.read(db, service.account(db, account_id))[0]["workflow"]
        assert sorted(o["status"] for o in wf["watch_orders"]) == ["pending", "pending", "position"]
        assert db.query(m.Command).count() == 3
    for index in (0, 2):
        fill(database, account_id, broker, index)
        tick(database, account_id)
    verify_notice("touch_filled")
    if be:
        from alerts.storage import now_ms
        from alerts.trading import bridge

        from adapters.mt4.agent.journal import canonical

        snap = broker.snapshot()
        bid, ask = ("1.10500", "1.10510") if buy else ("1.09490", "1.09500")
        snap["quotes"]["EURUSD"].update(bid=bid, ask=ask, observed_at=now_ms())
        with broker.db:
            broker.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
        with database.begin() as db:
            acct = service.account(db, account_id)
            bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(dict(snap, sequence=acct.sequence+1)))
        for _ in range(3):
            tick(database, account_id)
            command, _ = roundtrip(database, account_id, broker)
            assert command["payload"]["action"] == "modify"
        tick(database, account_id)
        assert all(o["sl"] == line["price"] for o in broker.snapshot()["orders"])
        assert all(float(o.get("tp") or 0) == float(first["intent"].get("tp") or 0)
                   for o in broker.snapshot()["orders"])
        with database.begin() as db:
            assert db.query(m.Command).count() == 6


def test_partial_ticket_is_not_full_fill(monkeypatch):
    from alerts.trading import workflow_issues

    captured = []
    monkeypatch.setattr(workflow_issues, "touch_notice",
                        lambda *args, **kwargs: captured.append((args[5], kwargs["reason"])))
    progress = dict(triggered=True, parts=1, orders=[dict(status="position", lots="0.02")],
                    filled="0.01", planned="0.02", cancelled="0.01", position="0.01",
                    pending="0", unsent="0", rejected="0", unknown="0")
    wf = dict(plan_id="plan", approved_version=1, watch_grant=True, watch_reliable=True,
              freshness="fresh", touch_progress=progress, in_flight=[], remaining="0.01", positions=1)
    class Empty:
        def scalar(self, query):
            return None
    from types import SimpleNamespace
    workflow_issues.touch_fill_notices(Empty(), SimpleNamespace(id="demo"), wf,
                                       {"plan": trend("sell_stop")}, 1000)
    assert captured[0][1] == "touch_partial"
    assert "0.01 / 0.02" in captured[0][0] and "0.01 手已撤销" in captured[0][0]
