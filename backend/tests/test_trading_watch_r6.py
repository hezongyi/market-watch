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


@pytest.mark.parametrize("buy", [True, False])
@pytest.mark.parametrize("frame,be,tp,amendment", [
    *[(frame, be, tp, None) for frame in ("H1", "H4", "D1")
      for be in (False, True) for tp in (False, True)],
    ("H4", False, False, "pending"),
    ("D1", False, True, "partial"),
    ("D1", True, True, "partial"),
    ("H1", False, False, "filled"),
    ("H1", False, True, "filled"),
])
def test_watch_signed_entry(database, account_id, broker, monkeypatch, frame, buy, be, tp, amendment):
    from types import SimpleNamespace

    from alerts import runtime_health
    from alerts.storage import Preference
    from alerts.trading import (
        entry_preparation,
        entry_signal,
        managed_exit,
        trend_pending,
        workflow_actions,
    )

    with database.begin() as db:
        heartbeat = db.get(Preference, runtime_health.key("trading_management"))
        heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 14}}
    for flag in ("oms_watch_accounts", "oms_trend_pending_accounts"):
        monkeypatch.setattr(settings, flag, frozenset({account_id}))
    monkeypatch.setattr(entry_signal, "bind", lambda *a, **kw: None)
    monkeypatch.setattr(managed_exit, "verify_plan_trends", lambda *a, **kw: None)
    monkeypatch.setattr(entry_signal, "verify_source", lambda *a: {"bid": "1.10000"})
    line = {"price": "1.10200" if buy else "1.09800", "reference_end": 1}
    monkeypatch.setattr(trend_pending, "projection", lambda *a: dict(line, history_gaps=[]) if len(a) > 4 and a[4] else line.copy())
    broker.broker_time = "2026.12.31 10:00:00"  # Native timestamp required for history matching.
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
        with monkeypatch.context() as closure:
            closure.setattr("alerts.trading.entry_session.closed", lambda *a: True)
            waiting = workflow_actions.preview(db, acct, row, ctx)
            assert not waiting["issues"] and waiting["deferred_entry"]
            assert "MARKET_CLOSED" in waiting["waiting"] and not waiting["immediate"]
        quote["observed_at"] = stamp
        line["reference_end"] = 2
        with pytest.raises(CapabilityError, match="重新审阅"):
            workflow_actions.start(db, acct, q, ctx)
        with pytest.raises(CapabilityError, match="重新审阅"):
            entry_preparation.approve(db, acct, schemas.ApprovePlan(**request), ctx=ctx)
        assert not db.query(m.Command).count()
        if frame == "H4" and not amendment:
            with monkeypatch.context() as closure:
                closure.setattr("alerts.trading.entry_session.closed", lambda *a: True)
                quote["observed_at"] -= 60000
                workflow_actions.start(db, acct, preview(), ctx)
                from alerts.trading import management
                management.tick(db, acct)
                assert not db.query(m.Command).count()
                acct.snapshot = {**acct.snapshot, "quotes": {**acct.snapshot["quotes"],
                    "EURUSD": {**quote, "observed_at": stamp}}}
        else:
            workflow_actions.start(db, acct, preview(), ctx)
    for expected in ("0.01", "0.02", "0.02"):
        tick(database, account_id)
        command, _ = roundtrip(database, account_id, broker)
        terms = command["payload"]
        assert terms["lots"] == expected and terms["gtc"] and terms["sl"]
        assert float(terms.get("tp") or 0) == float(first["intent"].get("tp") or 0)
    def verify_notice(reason):
        from alerts.storage import now_ms
        from alerts.trading.workflow_issues import protection_notices, touch_fill_notices
        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = workflow.read(db, acct)[0]
            for _ in range(2):
                notify = protection_notices if reason in {"take_profit", "break_even"} else touch_fill_notices
                notify(db, acct, plan["workflow"], {plan["id"]: plan["approved_spec"]}, now_ms())
            db.flush()
            assert sum(e.payload.get("reason") == reason for e in db.query(m.Event)) == 1
            assert service.watch_health(db, acct)["notifications"]
    verify_notice("touch_placed")
    # S01: keep one signed group through two bar projections and broker history.
    lifecycle = frame == "H1" and be and tp and not amendment
    if lifecycle:
        tickets = {o["ticket"] for o in broker.snapshot()["orders"]}
        line.update(price="1.10210" if buy else "1.09790", reference_end=3)
        changed = set()
        for _ in tickets:
            tick(database, account_id)
            cmd, _ = roundtrip(database, account_id, broker)
            assert cmd["payload"]["action"] == "modify"
            changed.add(cmd["payload"]["ticket"])
        assert changed == tickets
        assert all(o["open_price"] == line["price"] and o["sl"] == first["intent"]["sl"]
                   and o["tp"] == first["intent"]["tp"] for o in broker.snapshot()["orders"])
        line["reference_end"] = 4
        tick(database, account_id)
        with database.begin() as db:
            assert db.query(m.Command).count() == 6
            assert workflow.read(db, service.account(db, account_id))[0]["workflow"]["watch_grant"]
    if amendment == "pending":
        from copy import deepcopy

        with database.begin() as db:
            acct = service.account(db, account_id)
            row = db.get(m.Plan, request["plan_id"])
            revised = deepcopy(body)
            revised["steps"][0]["intent"]["tp"] = "1.10900" if buy else "1.09100"
            candidate = service.save_plan(db, acct, schemas.SavePlan(
                account_id=account_id, plan_id=row.id, expected_version=1,
                idempotency_key="edit", spec=revised))
            assert not workflow_actions.replacement(db, acct, row, schemas.PlanSpec.model_validate(revised))
        line.update(price="1.10210" if buy else "1.09790", reference_end=3)
        tick(database, account_id)
        cmd, _ = roundtrip(database, account_id, broker)
        assert cmd["payload"]["action"] == "modify" and not cmd["payload"].get("tp")
        with database.begin() as db:
            acct = service.account(db, account_id)
            row = db.get(m.Plan, request["plan_id"])
            workflow_actions.change(db, acct, schemas.WorkflowControl(
                account_id=account_id, plan_id=row.id, version=2, approved_version=1,
                control_seq=workflow_actions.control(db, row).sequence,
                control="pause_risk", idempotency_key="pause"))
        for i in range(3):
            tick(database, account_id)
            cmd, _ = roundtrip(database, account_id, broker)
            assert cmd["payload"]["action"] == "cancel"
            with database.begin() as db:
                acct = service.account(db, account_id)
                row = db.get(m.Plan, request["plan_id"])
                assert workflow_actions.replacement(
                    db, acct, row, schemas.PlanSpec.model_validate(revised)) == (i == 2)
        with database.begin() as db:
            acct = service.account(db, account_id)
            row = db.get(m.Plan, request["plan_id"])
            request.update(version=2, digest=candidate["digest"], idempotency_key="restart")
            workflow_actions.start(db, acct, preview(), ctx)
        tick(database, account_id)
        cmd, _ = roundtrip(database, account_id, broker)
        assert cmd["payload"]["tp"] == revised["steps"][0]["intent"]["tp"]
        return
    fill(database, account_id, broker, 1)
    tick(database, account_id)
    verify_notice("touch_partial")
    with database.begin() as db:
        wf = workflow.read(db, service.account(db, account_id))[0]["workflow"]
        assert sorted(o["status"] for o in wf["watch_orders"]) == ["pending", "pending", "position"]
        assert db.query(m.Command).count() == (6 if lifecycle else 3)
    if amendment == "partial":
        from alerts.trading import bridge
        from test_trading_handoff import prepare

        from adapters.mt4.agent.journal import canonical

        snap = broker.snapshot()
        bid, ask = ("1.10300", "1.10310") if buy else ("1.09690", "1.09700")
        snap["quotes"]["EURUSD"].update(bid=bid, ask=ask)
        with broker.db:
            broker.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
        with database.begin() as db:
            acct = service.account(db, account_id)
            bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(dict(snap, sequence=acct.sequence+1)))
            pos = db.query(m.Position).one()
            common = {key: first["intent"][key] for key in (
                "symbol", "rule_version", "max_loss_usd", "max_spread", "max_deviation"
            )}
            target = "1.10900" if buy else "1.09100"
            amended = dict(title="Only existing fill", schema_version=2, positions={"p0":pos.id},
                           management_end="until_flat", expires_at=None, notify_ntfy=True,
                           max_account_risk_usd=body["max_account_risk_usd"],
                           steps=[dict(id="target_p0", module="protection", condition=dict(kind="immediate"),
                                       intent=dict(**common, action="modify", position_step="p0", tp=target))])
            approval = prepare(db, acct, amended, pid=request["plan_id"], version=1)
            with monkeypatch.context() as disabled:
                disabled.setattr(settings, "oms_watch_accounts", frozenset())
                assert "RECONCILIATION_REQUIRED" in service.preview(db, acct, db.get(m.Plan, request["plan_id"]))["issues"]
            with monkeypatch.context() as old_gateway:
                old_gateway.setitem(acct.snapshot, "gateway_workflow", 13)
                with pytest.raises(CapabilityError):
                    service.apply_plan(db, acct, approval)
            result = service.apply_plan(db, acct, approval)
            assert result["approved_version"] == 1 and result["watch_scope"]["version"] == 2
            assert not result["workflow"]["candidate_version"]
        tick(database, account_id)
        command, _ = roundtrip(database, account_id, broker)
        verify_notice("take_profit")
        assert command["payload"]["ticket"] == snap["orders"][1]["ticket"]
        assert command["payload"]["action"] == "modify"
        for i in (0, 2):
            fill(database, account_id, broker, i)
            tick(database, account_id)
        assert [o["tp"] for o in broker.snapshot()["orders"]] == [
            first["intent"]["tp"], target, first["intent"]["tp"]]
        with database.begin() as db:
            assert db.query(m.Command).count() == 4
            assert db.query(m.Assignment).count() == 3
            from decimal import Decimal

            from alerts.trading import watch_triggers
            levels, _ = watch_triggers.read(db, service.account(db, account_id))
            for i, order in enumerate(broker.snapshot()["orders"]):
                expected = ((buy, Decimal("1.10400" if buy else "1.09600")),) if be and i != 1 else ()
                assert levels[order["ticket"]] == expected
            view = workflow.read(db, service.account(db, account_id))[0]["workflow"]
            assert view["phase"] == ("managed" if be else "fixed_stop"), view
            if be:
                amended["positions"] = {f"p{i}": p.id for i, p in enumerate(db.query(m.Position))}
                amended["steps"] = []
                for alias in amended["positions"]:
                    amended["steps"].append(dict(id="guard_"+alias, module="protection",
                        condition=dict(kind="at_or_above" if buy else "at_or_below",
                                       source="mt4_exit_v1", threshold="1.10400" if buy else "1.09600"),
                        intent=dict(**common, action="modify", position_step=alias, sl_policy="entry_break_even_v1")))
                approval = prepare(db, service.account(db, account_id), amended, pid=request["plan_id"], version=2)
                applied = service.apply_plan(db, service.account(db, account_id), approval)
                assert applied["approved_version"] == 3 and "watch_scope" not in applied
        return
    for index in (0, 2):
        fill(database, account_id, broker, index)
        tick(database, account_id)
    verify_notice("touch_filled")
    if amendment == "filled":
        from alerts.trading import bridge

        from adapters.mt4.agent.journal import canonical

        snap = broker.snapshot()
        bid, ask = ("1.10300", "1.10310") if buy else ("1.09690", "1.09700")
        snap["quotes"]["EURUSD"].update(bid=bid, ask=ask)
        with broker.db:
            broker.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
        with database.begin() as db:
            acct = service.account(db, account_id)
            bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(dict(snap, sequence=acct.sequence+1)))
        from test_trading_handoff import prepare

        with database.begin() as db:
            acct = service.account(db, account_id)
            plan = db.get(m.Plan, request["plan_id"])
            positions = {f"p{i}": p.id for i, p in enumerate(db.query(m.Position))}
            assert len(positions) == 3
            steps = []
            for alias in positions:
                common = {key: first["intent"][key] for key in (
                    "symbol", "rule_version", "max_loss_usd", "max_spread", "max_deviation"
                )}
                common.update(action="modify", position_step=alias)
                steps.append(dict(id="guard_"+alias, module="protection",
                    condition=dict(kind="at_or_above" if buy else "at_or_below",
                                   source="mt4_exit_v1", threshold="1.10400" if buy else "1.09600"),
                    intent=dict(**common, sl_policy="entry_break_even_v1")))
                steps.append(dict(id="target_"+alias, module="protection",
                    condition=dict(kind="immediate"),
                    intent=dict(**common, tp="1.10900" if buy else "1.09100")))
            amended = dict(title="Protect fills", schema_version=2, positions=positions,
                           management_end="until_flat", expires_at=None, notify_ntfy=True,
                           max_account_risk_usd=body["max_account_risk_usd"], steps=steps)
            approval = prepare(db, acct, amended, pid=plan.id, version=1)
            assert plan.approved_version == 1
            acct.generation += 1
            with pytest.raises(CapabilityError, match="重新预览"):
                service.apply_plan(db, acct, approval)
            acct.generation -= 1
            assert service.apply_plan(db, acct, approval)["watch_protection"]
            assert plan.approved_version == 2
            with pytest.raises(CapabilityError):
                service.apply_plan(db, acct, approval)
            from alerts.trading import management
            quote = acct.snapshot["quotes"]["EURUSD"]
            quote["ask"] = "1.10400" if buy else "1.09800"
            management.tick(db, acct)
            assert plan.state == "active"
            quote["ask"] = ask
        for _ in range(3):
            tick(database, account_id)
            cmd, _ = roundtrip(database, account_id, broker)
            assert cmd["payload"]["action"] == "modify"
        assert all(o["tp"] == steps[1]["intent"]["tp"] for o in broker.snapshot()["orders"])
        if not tp:
            for version, price in enumerate(
                ("1.11000", "1.10900") if buy else ("1.09000", "1.09100"), start=2
            ):
                for step in steps[1::2]:
                    step["intent"]["tp"] = price
                with database.begin() as db:
                    acct = service.account(db, account_id)
                    approval = prepare(db, acct, amended, pid=request["plan_id"], version=version)
                    service.apply_plan(db, acct, approval)
                for _ in range(3):
                    tick(database, account_id)
                    cmd, _ = roundtrip(database, account_id, broker)
                    assert cmd["payload"]["action"] == "modify"
                assert all(o["tp"] == price and o["sl"] == first["intent"]["sl"]
                           for o in broker.snapshot()["orders"])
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
            assert db.query(m.Command).count() == (9 if lifecycle else 6)
        verify_notice("break_even")
        if lifecycle:
            verify_history_exit(database, account_id, broker, request["plan_id"], tickets)


def verify_history_exit(database, account_id, broker, pid, tickets):
    """Replay broker-side TP history, including repeated checks after the final exit."""
    from alerts.trading import bridge

    from adapters.mt4.agent.journal import canonical

    for remaining in (2, 1, 0):
        snap = broker.snapshot()
        order = snap["orders"].pop()
        snap["history"].append(dict(order, status="closed", close_price=order["tp"],
                                    close_time="2026.12.31 18:00:00"))
        with broker.db:
            broker.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
        with database.begin() as db:
            acct = service.account(db, account_id)
            bridge.sync(db, acct, 1, schemas.Snapshot.model_validate(dict(snap, sequence=acct.sequence+1)))
        for _ in range(2):
            tick(database, account_id)
        with database.begin() as db:
            w = workflow.read(db, service.account(db, account_id), pid)[0]["workflow"]
            assert w["positions"] == remaining and not w["pending"] and not w["in_flight"]
            assert w["group"] == ("watching" if remaining else "ended"), w
            assert db.query(m.Event).filter_by(plan_id=pid, kind="plan_completed").count() == int(not remaining)
            assert db.query(m.Command).count() == 9
    assert w["outcome_code"] == "closed"
    assert {o["ticket"] for o in broker.snapshot()["history"]} == tickets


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
