"""Cross-version authority, using a durable, offline demo terminal."""
from copy import deepcopy
from decimal import Decimal
from itertools import combinations

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import management, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from sqlalchemy import select
from test_trading_commands import account_id as demo_account
from test_trading_commands import intent, snapshot
from test_trading_management import roundtrip

from adapters.mt4.agent.mock import MockTerminal

account_id = demo_account


def steps():
    shared = {key: intent()[key] for key in ("symbol", "rule_version", "max_spread", "max_deviation", "max_loss_usd")}
    sell = intent(order_type="sell", price="1.10000", sl="1.10300", tp="1.08000")
    level = dict(kind="at_or_above", source="mt4_r_v1", threshold="1")
    return [
        dict(id="entry", module="entry", intent=sell),
        dict(id="protect", module="protection", after="entry", condition=level,
             intent=dict(shared, action="modify", position_step="entry", sl_policy="entry_break_even_v1")),
        dict(id="add", module="add", trigger="entry", condition=dict(level, threshold="1.8"), intent=sell),
        dict(id="half", module="exit", after="entry", condition=dict(level, threshold="2"),
             intent=dict(shared, action="close", position_step="entry", original_fraction="0.5")),
    ]


def spec():
    return dict(title="EURUSD sell", max_account_risk_usd="400", expires_at=now_ms()+300_000, steps=[])


def test_module_matrix():
    for n in range(1, 5):
        for rules in combinations(steps(), n):
            fields = dict(spec(), schema_version=2, steps=list(rules))
            if rules[0]["module"] != "entry":
                fields["positions"] = {"entry": "p1"}
                for rule in rules:
                    rule.pop("after", None)
            assert len(s.PlanSpec.model_validate(fields).steps) == n


def open_once(database, aid, terminal, *, notify=False):
    with database.begin() as db:
        acct = service.account(db, aid)
        entry = steps()[0]
        entry.pop("module")
        draft = service.save_plan(db, acct, s.SavePlan(account_id=aid, expected_version=0,
            idempotency_key="draft", spec=dict(spec(), steps=[entry])))
        pid = draft["id"]
        service.approve_plan(db, acct, s.ApprovePlan(account_id=aid, plan_id=pid, version=1,
            digest=draft["digest"], idempotency_key="approve"))
        q = s.SubmitCommand(account_id=aid, plan_id=pid, version=1, step_id="entry", idempotency_key="open")
        first = service.submit_command(db, acct, q)
    roundtrip(database, aid, terminal)
    with database.begin() as db:
        acct = service.account(db, aid)
        assert service.submit_command(db, acct, q)["id"] == first["id"]
        candidate = dict(draft["spec"], schema_version=2, steps=[steps()[i] for i in (0,1,3)])
        if notify:
            candidate["notify_ntfy"] = True
        result = service.save_plan(db, acct, s.SavePlan(account_id=aid, plan_id=pid, expected_version=1,
            idempotency_key="change", spec=candidate))
        with pytest.raises(CapabilityError) as err:
            service.approve_plan(db, acct, s.ApprovePlan(account_id=aid, plan_id=pid, version=2,
                digest=result["digest"], idempotency_key="unsafe"))
        assert err.value.code == "APPROVAL_IN_USE"
        check = service.preview(db, acct, db.get(m.Plan, pid))
        assert not check["issues"]
        return s.ApplyPlan(account_id=aid, plan_id=pid, version=2, approved_version=1, digest=result["digest"],
                           review_digest=check["review_digest"], idempotency_key="apply")


def quote(acct, ask):
    snap = deepcopy(acct.snapshot)
    snap["quotes"]["EURUSD"].update(ask=ask, bid=str(Decimal(ask) - Decimal("0.00010")), observed_at=now_ms())
    acct.snapshot = snap


def test_apply_after_fill_once(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    for _ in range(2):
        with database.begin() as db:
            acct = service.account(db, account_id)
            result = service.idempotent(db, acct, q, service.apply_plan)
            assert result["approved_version"] == 2
            assert result["watch"]["next"] == "Ask ≤ 1.09700 · 保本"
            management.tick(db, acct)
            assert len(list(db.scalars(select(m.Command)))) == 1
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09700")
        management.tick(db, acct)
    frame, _ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["sl"] == "1.10000"
    with database.begin() as db:
        management.tick(db, service.account(db, account_id))
        view=service.plan_view(db,db.get(m.Plan,q.plan_id))
        half=next(row for row in view["rules"] if row["module"]=="exit")
        assert half["price_places"]==5 and Decimal(half["close_lots"])==Decimal("0.05")
        assert sorted(c.payload["action"] for c in db.scalars(select(m.Command))) == ["modify", "open"]
        assert all(r.approved_at for r in db.scalars(select(m.Revision)))
    terminal.close()


@pytest.mark.parametrize("change", ["quote", "quantity", "sl", "approval", "stopped"])
def test_stale_review_does_not_apply(database, account_id, tmp_path, change):
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, q.plan_id)
        if change == "quote":
            quote(acct, "1.09700")
        elif change == "approval":
            q = q.model_copy(update={"approved_version": 99})
        elif change == "stopped":
            plan.state = "stopped"
        else:
            snap = deepcopy(acct.snapshot)
            snap["orders"][0]["lots" if change == "quantity" else "sl"] = "0.05"
            acct.snapshot = snap
        with pytest.raises(CapabilityError) as err:
            service.apply_plan(db, acct, q)
        assert err.value.code in {"VERSION_CONFLICT", "REVIEW_CHANGED"}
        assert plan.approved_version == 1
        assert len(list(db.scalars(select(m.Command)))) == 1
    terminal.close()


def test_generation_revoked_before_dispatch(database, account_id, tmp_path):
    from alerts.trading import bridge

    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        service.apply_plan(db, acct, q)
        quote(acct, "1.09700")
        management.tick(db, acct)
    with database.begin() as db:
        acct = service.account(db, account_id)
        db.scalar(select(m.Assignment).where(m.Assignment.ended_at.is_(None))).ended_at = now_ms()
        db.flush()
        assert bridge.dispatch(db, acct, 1) is None
        assert db.scalar(select(m.Command).where(m.Command.version == 2)).state == "rejected"
    terminal.close()


@pytest.mark.parametrize("keep_ticket", [True, False])
def test_reordered_rules_inherit_protection_and_original_r(database, account_id, tmp_path, keep_ticket):
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump(), preserve_ticket=keep_ticket)
    q = open_once(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        result = service.apply_plan(db, acct, q)
        quote(acct, "1.09700")
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    terminal.close()
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump(), preserve_ticket=keep_ticket)
    with database.begin() as db:
        acct = service.account(db, account_id)
        candidate = deepcopy(result["spec"])
        protect = candidate["steps"].pop(1)
        old = protect.pop("rule_id")
        protect["id"] = "renamed"
        protect["priority"] = 9
        candidate["steps"].append(protect)
        change = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, plan_id=q.plan_id, expected_version=2,
            idempotency_key="v3", spec=candidate))
        assert change["spec"]["steps"][-1]["rule_id"] == old
        review = service.preview(db, acct, db.get(m.Plan, q.plan_id))
        assert review["steps"][-1]["state"] == "completed"
        service.apply_plan(db, acct, q.model_copy(update=dict(version=3, approved_version=2,
            digest=change["digest"], review_digest=review["review_digest"])))
        quote(acct, "1.09700")
        management.tick(db, acct)
        assert len(list(db.scalars(select(m.Command)))) == 2
        quote(acct, "1.09400")
        management.tick(db, acct)
    if keep_ticket:
        execute = terminal.execute

        def selected_live_remainder(frame):
            receipt = execute(frame)
            receipt["evidence"]["order"] = receipt["evidence"]["remaining_order"]
            return receipt

        terminal.execute = selected_live_remainder
    frame, _ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["lots"] == "0.05"
    with database.begin() as db:
        pos = db.scalar(select(m.Position))
        assert pos.anchor["sl"] == "1.10300"
        assert pos.remaining_lots == "0.05"
        assert pos.ticket == terminal.snapshot()["orders"][0]["ticket"]
    terminal.close()


def test_expired_entry_amended_next_day_with_fresh_quote(database, account_id, tmp_path, monkeypatch):
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    terminal.close()
    tomorrow = now_ms() + 86_400_000
    monkeypatch.setattr(service, "now_ms", lambda: tomorrow)
    monkeypatch.setattr("alerts.trading.revisions.now_ms", lambda: tomorrow)
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, q.plan_id)
        plan.state = "expired"
        acct.observed_at = tomorrow
        snap = deepcopy(acct.snapshot)
        snap["captured_at"] = tomorrow
        snap["quotes"]["EURUSD"]["observed_at"] = tomorrow
        acct.snapshot = snap
        draft = deepcopy(db.get(m.Revision, (plan.id, 2)).spec)
        draft["expires_at"] = tomorrow + 3_600_000
        saved = service.save_plan(db, acct, s.SavePlan(account_id=account_id, plan_id=plan.id,
            expected_version=2, idempotency_key="next-day", spec=draft))
        review = service.preview(db, acct, plan)
        assert review["issues"] == []
        assert review["steps"][1]["side"] == "Ask"
        assert review["steps"][1]["comparison"] == "≤"
        assert Decimal(review["steps"][1]["level"]) == Decimal("1.09700")
        result = service.apply_plan(db, acct, q.model_copy(update=dict(version=3, digest=saved["digest"],
                                                         review_digest=review["review_digest"])))
        assert result["state"] == "active"
        with pytest.raises(CapabilityError) as err:
            service.submit_command(db, acct, s.SubmitCommand(account_id=account_id, plan_id=plan.id,
                version=3, step_id="entry", idempotency_key="forbidden-reopen"))
        assert err.value.code == "ENTRY_LOCKED"
        assert len(list(db.scalars(select(m.Command)))) == 1


@pytest.mark.parametrize("preserve",[True,False])
def test_existing_legacy_half_is_carried_not_repeated(database, account_id, tmp_path, preserve):
    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump(), preserve_ticket=preserve)
    rules = [steps()[i] for i in (0, 3)]
    legacy = [{k: v for k, v in step.items() if k != "module"} for step in rules]
    with database.begin() as db:
        acct = service.account(db, account_id)
        saved = service.save_plan(db, acct, s.SavePlan(account_id=account_id, expected_version=0,
            idempotency_key="original", spec=dict(spec(), steps=legacy)))
        pid = saved["id"]
        service.approve_plan(db, acct, s.ApprovePlan(account_id=account_id, plan_id=pid,
            version=1, digest=saved["digest"], idempotency_key="first"))
        service.control_plan(db, acct, s.ControlPlan(account_id=account_id, plan_id=pid,
            version=1, control="activate", idempotency_key="activate"))
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09400")
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        # Only the legacy command journal exists before bk67.
        for table in (m.PositionOrder,m.Assignment,m.Position,m.TradingGroup):
            db.execute(table.__table__.delete())
        change = service.save_plan(db, acct, s.SavePlan(account_id=account_id, expected_version=1,
            idempotency_key="change", plan_id=pid, spec=dict(spec(), schema_version=2, steps=rules)))
        result = service.preview(db, acct, db.get(m.Plan, pid))
        assert result["issues"] == []
        assert result["steps"][1]["state"] == "completed"
        service.apply_plan(db, acct, s.ApplyPlan(account_id=account_id, plan_id=pid,
            version=2, approved_version=1, digest=change["digest"], idempotency_key="apply",
            review_digest=result["review_digest"]))
        legs=list(db.scalars(select(m.PositionOrder)))
        assert len(legs)==2 and len({leg.ticket for leg in legs})==(1 if preserve else 2)
        from alerts.trading import positions
        from alerts.trading.handoff import verified_order
        db.execute(m.PositionOrder.__table__.delete())
        positions.restore_missing_legacy_links(db,acct)
        positions.restore_missing_legacy_links(db,acct)
        assert len(list(db.scalars(select(m.PositionOrder))))==2
        assert verified_order(db,acct,db.scalar(select(m.Position)))["ticket"]==acct.snapshot["orders"][0]["ticket"]
        quote(acct, "1.09400")
        management.tick(db, acct)
        assert len(list(db.scalars(select(m.Command)))) == 2
    terminal.close()


@pytest.mark.parametrize("stop,modify", [("1.10200", True), ("1.10400", False)])
def test_fixed_protection_never_loosens(database, account_id, tmp_path, stop, modify):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, q.plan_id)
        body = deepcopy(db.get(m.Revision, (q.plan_id, 2)).spec)
        guard = body["steps"][1]
        guard["intent"].pop("sl_policy")
        guard["intent"]["sl"] = stop
        guard["condition"] = dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.10020")
        candidate = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, plan_id=q.plan_id,
            expected_version=2, spec=body, idempotency_key="protection"))
        check = service.preview(db, acct, plan)
        assert check["issues"] == []
        assert check["immediate"] == (["protect"] if modify else [])
        service.apply_plan(db, acct, q.model_copy(update=dict(version=3, digest=candidate["digest"],
                                              review_digest=check["review_digest"])))
        management.tick(db, acct)
    if modify:
        frame, _ = roundtrip(database, account_id, terminal)
        assert frame["payload"]["sl"] == stop
    with database.begin() as db:
        management.tick(db, service.account(db, account_id))
        assert len(list(db.scalars(select(m.Command)))) == (2 if modify else 1)
    terminal.close()


def test_missing_commission_is_not_a_confirmed_zero(database, account_id):
    from alerts.trading import bridge
    from alerts.trading.archive_query import net

    order = dict(ticket="fee-1", symbol="EURUSD", order_type="sell", lots="0.1", sl="1.11", tp="0",
                 open_price="1.10", close_price="1.09", status="closed", open_time="2026.01.01 02:30:00",
                 broker_time="2026.01.02 10:45:00", profit="100", swap="0")
    for seq, amount in [(2, None), (3, Decimal("100"))]:
        with database.begin() as db:
            acct = service.account(db, account_id)
            data = snapshot().model_dump()
            if seq == 3:
                order["commission"] = "0"
            data.update(sequence=seq, history=[order])
            bridge.sync(db, acct, 1, s.Snapshot.model_validate(data))
            db.flush()
            fact = db.scalar(select(m.ArchiveOrder).where(m.ArchiveOrder.account_id == account_id))
            assert net(fact) == (amount, False)
            assert fact.facts["missing_fields"] == (["commission"] if seq == 2 else [])


def test_verified_flat_plan_finishes_after_restart(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "demo.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, q.plan_id)
        body = deepcopy(db.get(m.Revision, (q.plan_id, 2)).spec)
        close = body["steps"].pop()
        close["intent"].pop("original_fraction")
        close["intent"]["close_remaining"] = True
        close["condition"] = dict(kind="at_or_above", source="mt4_exit_v1", threshold="1.09900")
        body["steps"] = [body["steps"][0], close]
        change = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, plan_id=q.plan_id,
            expected_version=2, spec=body, idempotency_key="flat"))
        check = service.preview(db, acct, plan)
        service.apply_plan(db, acct, q.model_copy(update=dict(version=3, digest=change["digest"],
                                              review_digest=check["review_digest"])))
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    terminal.close()
    for _ in range(2):
        with database.begin() as db:
            acct = service.account(db, account_id)
            management.tick(db, acct)
            db.flush()
            assert db.get(m.Plan, q.plan_id).state == "completed"
            assert not db.scalar(select(m.Assignment).where(m.Assignment.ended_at.is_(None)))
            assert len(list(db.scalars(select(m.Event).where(m.Event.kind == "plan_completed")))) == 1
            assert len(list(db.scalars(select(m.Command)))) == 2


def test_plan_timeline_exposes_protection_decision_without_private_payload(database,account_id,tmp_path):
    terminal=MockTerminal(tmp_path/"demo.db",snapshot().model_dump())
    request=open_once(database,account_id,terminal)
    with database.begin() as db:
        acct=service.account(db,account_id)
        facts=dict(current_sl="1.10300",target_sl="1.10400",ticket="123")
        service.event(db,acct,"capture_protection_noop",dict(facts,internal="omit"),plan_id=request.plan_id)
        db.flush()
        result=service.plan_view(db,db.get(m.Plan,request.plan_id))
        assert [e["payload"] for e in result["timeline"] if e["kind"]=="capture_protection_noop"]==[facts]
    terminal.close()


def test_watch_filled_append_only(database, account_id, tmp_path, monkeypatch):
    from alerts.config import settings

    terminal = MockTerminal(tmp_path / "broker.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        service.apply_plan(db, acct, q)
        for name in ("oms_watch_accounts", "oms_touch_accounts"):
            monkeypatch.setattr(settings, name, frozenset({acct.id}))
        plan = db.get(m.Plan, q.plan_id)
        candidate = deepcopy(db.get(m.Revision, (plan.id, 2)).spec)
        last = steps()[3]
        last["id"] = "final"
        last["condition"]["threshold"] = "4"
        last["intent"].pop("original_fraction")
        last["intent"]["close_remaining"] = True
        candidate["steps"].append(last)

        def save(body):
            return service.save_plan(db, acct, s.SavePlan(account_id=acct.id, plan_id=plan.id,
                expected_version=2, idempotency_key="append", spec=body))

        with pytest.raises(CapabilityError) as exc:
            save(dict(candidate, max_account_risk_usd="500"))
        assert exc.value.code == "WATCH_POLICY"
        saved = save(candidate)
        review = service.preview(db, acct, plan)
        assert not review["issues"]
        service.apply_plan(db, acct, q.model_copy(update=dict(version=3, approved_version=2,
            digest=saved["digest"], review_digest=review["review_digest"])))
        assert plan.approved_version == 3
        assert len(list(db.scalars(select(m.Command)))) == 1
    terminal.close()
