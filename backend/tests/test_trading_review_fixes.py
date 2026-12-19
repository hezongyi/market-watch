"""Regression coverage for the PR #177 independent fix review."""

import time
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import now_ms
from alerts.trading import bridge, management, plan_history, positions, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.archive_query import pnl
from alerts.trading.domain import digest, order_hash
from sqlalchemy import select
from test_trading_commands import intent, snapshot
from test_trading_handoff import external_order, external_spec, prepare
from test_trading_management import roundtrip
from test_trading_revisions import open_once, quote, spec, steps

from adapters.mt4.agent.mock import MockTerminal


@pytest.fixture
def account_id(database):
    snap = snapshot()
    with database.begin() as db:
        account = m.Account(identity=snap.identity.model_dump(),
            token_hash=bridge.digest_token("test-token"), enabled=True,
            snapshot=snap.model_dump(), observed_at=now_ms(), generation=1, sequence=1)
        db.add(account)
        db.flush()
        return account.id


def _quote_raw(acct, bid, ask):
    snap = deepcopy(acct.snapshot)
    snap["quotes"]["EURUSD"].update(bid=bid, ask=ask, observed_at=now_ms())
    acct.snapshot = snap


def test_renamed_protection_keeps_completed_fractional_exit(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "rename.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        revision = db.get(m.Revision, (q.plan_id, 2))
        changed = deepcopy(revision.spec)
        for entry in changed["steps"]:
            if entry.get("module") == "exit":
                entry["after"] = "protect"
        revision.spec = changed
        revision.digest = digest(changed)
        check = service.preview(db, acct, db.get(m.Plan, q.plan_id))
        assert check["issues"] == []
        q = q.model_copy(update={"digest": revision.digest,
                                 "review_digest": check["review_digest"]})
        service.apply_plan(db, acct, q)
        quote(acct, "1.09400")
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09400")
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, q.plan_id)
        body = deepcopy(db.get(m.Revision, (q.plan_id, 2)).spec)
        protect = next(step for step in body["steps"] if step["module"] == "protection")
        half = next(step for step in body["steps"] if step["module"] == "exit")
        old_ids = (protect["rule_id"], half["rule_id"])
        protect["id"] = "protect-v3"
        half["after"] = "protect-v3"
        saved = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, plan_id=q.plan_id,
            expected_version=2, idempotency_key="rename-protection", spec=body))
        new_steps = {step["module"]: step for step in saved["spec"]["steps"]}
        assert (new_steps["protection"]["rule_id"], new_steps["exit"]["rule_id"]) == old_ids
        review = service.preview(db, acct, plan)
        assert review["issues"] == []
        assert review["immediate"] == []
        for row in review["steps"]:
            if row["module"] in {"protection", "exit"}:
                assert row["state"] == "completed" and row["change"] == "kept"
        service.apply_plan(db, acct, q.model_copy(update=dict(
            version=3, approved_version=2, digest=saved["digest"],
            review_digest=review["review_digest"], idempotency_key="apply-rename")))
        before = len(list(db.scalars(select(m.Command))))
        management.tick(db, acct)
        assert len(list(db.scalars(select(m.Command)))) == before
        pos = db.scalar(select(m.Position))
        assert Decimal(pos.remaining_lots) == Decimal("0.05")
        assert sum(c.payload["action"] == "close"
                   for c in db.scalars(select(m.Command))) == 1
    terminal.close()


def _initial_spec(side, price, stop, max_loss, *, max_account="400", group_budget=None, deviation="0.00020"):
    order = intent(order_type=side, price=price, sl=stop, max_loss_usd=max_loss,
                   max_deviation=deviation, tp="1.08000" if side == "sell" else "1.12000")
    body = dict(spec(), schema_version=2, max_account_risk_usd=max_account,
                steps=[{"id": "entry", "module": "entry", "intent": order}])
    if group_budget is not None:
        body["group_budget_usd"] = group_budget
    return body


@pytest.mark.parametrize("side,price,stop,failing_limit,passing_limit", [
    ("sell", "1.10000", "1.10300", "31", "32"),
    ("buy", "1.10010", "1.09000", "102", "103"),
])
def test_initial_worst_case_deviation_blocks_preview(database, account_id,
        side, price, stop, failing_limit, passing_limit):
    with database.begin() as db:
        acct = service.account(db, account_id)
        for limit, blocked in ((failing_limit, True), (passing_limit, False)):
            body = _initial_spec(side, price, stop, limit, max_account=limit)
            draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
                idempotency_key="entry-" + limit, spec=body))
            review = service.preview(db, acct, db.get(m.Plan, draft["id"]))
            if blocked:
                assert "RISK_LIMIT" in review["issues"]
                assert not review.get("review_digest")
            else:
                assert review["issues"] == []
                assert review.get("review_digest")


def test_initial_worst_case_checks_group_and_account_budgets(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        body = _initial_spec("sell", "1.10000", "1.10300", "100", group_budget="31")
        draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="group-cap", spec=body))
        review = service.preview(db, acct, db.get(m.Plan, draft["id"]))
        assert "GROUP_RISK_LIMIT" in review["issues"]

        existing = external_order("777")
        existing.update(lots="0.10", open_price="1.10000", sl="1.10300")
        acct.snapshot = {**acct.snapshot, "orders": [existing]}
        body = _initial_spec("buy", "1.10010", "1.09000", "400", max_account="130")
        body["steps"][0]["intent"]["max_loss_usd"] = "400"
        draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="account-cap", spec=body))
        review = service.preview(db, acct, db.get(m.Plan, draft["id"]))
        # Existing sell risk is 30 USD; buy worst case is 103 USD: 133 > 130.
        assert "ACCOUNT_RISK_LIMIT" in review["issues"]


def test_initial_worst_case_rechecked_at_dispatch(database, account_id, monkeypatch):
    with database.begin() as db:
        acct = service.account(db, account_id)
        body = _initial_spec("sell", "1.10000", "1.10300", "35", max_account="35")
        request = prepare(db, acct, body)
        service.apply_plan(db, acct, request.model_copy(update={"confirm_entry": True,
            "idempotency_key": "dispatch-worst"}))
        cmd = db.scalar(select(m.Command))
        assert cmd.state == "accepted"
        # The approved revision is immutable; an increase of the conversion rate
        # makes the same worst-case price exceed the approved limit before dispatch.
        revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
        revision.spec = deepcopy(revision.spec)
    monkeypatch.setattr("alerts.trading.initial.usd_tick_value", lambda *args: Decimal("1.2"))
    with database.begin() as db:
        acct = service.account(db, account_id)
        assert bridge.dispatch(db, acct, 1) is None
        cmd = db.get(m.Command, cmd.id)
        assert cmd.state == "rejected" and cmd.result["code"] == "RISK_LIMIT"
        assert not db.scalar(select(m.Event).where(m.Event.kind == "command_dispatched"))


def test_receipt_before_snapshot_waits_without_stopping_single_position(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "split.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        service.apply_plan(db, acct, q)
        quote(acct, "1.09400")
        management.tick(db, acct)
        cmd = db.scalar(select(m.Command).where(m.Command.step_id == "protect"))
        assert cmd and cmd.state == "accepted"
    with database.begin() as db:
        acct = service.account(db, account_id)
        frame = bridge.dispatch(db, acct, 1)
    receipt = terminal.execute(frame)
    with database.begin() as db:
        acct = service.account(db, account_id)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
        assert acct.snapshot.get("reconcile_next_snapshot")
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        assert db.get(m.Plan, q.plan_id).state == "active"
        assert len(list(db.scalars(select(m.Command)))) == 2
    time.sleep(0.01)
    with database.begin() as db:
        acct = service.account(db, account_id)
        snap = terminal.snapshot()
        snap["sequence"] = acct.sequence + 1
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        assert not acct.snapshot.get("reconcile_next_snapshot")
        quote(acct, "1.09400")
        management.tick(db, acct)
        half = db.scalar(select(m.Command).where(m.Command.step_id == "half"))
        assert half and half.state == "accepted"
    frame, _ = roundtrip(database, account_id, terminal)
    assert frame["payload"]["action"] == "close"
    with database.begin() as db:
        actions = [c.payload["action"] for c in db.scalars(select(m.Command))]
        assert actions.count("modify") == 1 and actions.count("close") == 1
        assert db.get(m.Plan, q.plan_id).state == "active"
    terminal.close()


def test_receipt_before_external_snapshot_still_stops_on_real_conflict(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "conflict.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        service.apply_plan(db, acct, q)
        quote(acct, "1.09400")
        management.tick(db, acct)
    with database.begin() as db:
        acct = service.account(db, account_id)
        frame = bridge.dispatch(db, acct, 1)
    receipt = terminal.execute(frame)
    with database.begin() as db:
        acct = service.account(db, account_id)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
    time.sleep(0.01)
    with database.begin() as db:
        acct = service.account(db, account_id)
        snap = terminal.snapshot()
        snap["sequence"] = acct.sequence + 1
        snap["orders"][0]["sl"] = "1.10200"
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        quote(acct, "1.09400")
        management.tick(db, acct)
        assert db.get(m.Plan, q.plan_id).state == "stopped"
        blocked = db.scalar(select(m.Event).where(m.Event.kind == "management_blocked"))
        assert blocked.payload["code"] == "MANUAL_POSITION_CONFLICT"
    terminal.close()


def _cross_plan_plans(database, aid, tmp_path, creation_order):
    terminal = MockTerminal(tmp_path / f"cross-{creation_order}.db", snapshot().model_dump())
    for label in ("A", "B"):
        with database.begin() as db:
            acct = service.account(db, aid)
            entry = dict(steps()[0])
            entry["intent"] = dict(entry["intent"], lots="0.10", price="1.10000",
                                   sl="1.10300", tp="1.08000")
            body = dict(spec(), schema_version=2, steps=[entry])
            request = prepare(db, acct, body)
            service.apply_plan(db, acct, request.model_copy(update={
                "confirm_entry": True, "idempotency_key": "open-" + label}))
        roundtrip(database, aid, terminal)
    with database.begin() as db:
        acct = service.account(db, aid)
        items = positions.list_positions(db, acct, s.PositionQuery(account_id=acct.id))["items"]
        items = sorted(items, key=lambda item: item["ticket"])
        assert len(items) == 2
        positions_by_label = {"A": items[0], "B": items[1]}
        shared = {key: intent()[key] for key in ("symbol", "rule_version", "max_spread",
                                                 "max_deviation", "max_loss_usd")}
        add = dict(id="add", module="add", trigger="p0",
            requires_break_even=False,
            condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.09610"),
            intent={**shared, "action": "open", "order_type": "sell", "price": "1.09600",
                    "lots": "0.05", "sl": "1.09800", "max_loss_usd": "15"})
        close = dict(id="flat", module="exit",
            condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.09610"),
            intent={**shared, "action": "close", "position_step": "p0", "close_remaining": True})
        specs = {
            "A": dict(spec(), schema_version=2,
                positions={"p0": positions_by_label["A"]["position_id"]},
                takeover={"p0": dict(plan_id=positions_by_label["A"]["manager_plan_id"],
                    version=positions_by_label["A"]["managed_version"],
                    generation=positions_by_label["A"]["generation"])},
                steps=[add], add_deadline=now_ms() + 240_000, max_adds=1, group_budget_usd="120"),
            "B": dict(spec(), schema_version=2,
                positions={"p0": positions_by_label["B"]["position_id"]},
                takeover={"p0": dict(plan_id=positions_by_label["B"]["manager_plan_id"],
                    version=positions_by_label["B"]["managed_version"],
                    generation=positions_by_label["B"]["generation"])},
                steps=[close]),
        }
        created = {}
        for label in creation_order:
            draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
                idempotency_key="create-" + "".join(creation_order) + label, spec=specs[label]))
            check = service.preview(db, acct, db.get(m.Plan, draft["id"]))
            assert check["issues"] == [], (label, check)
            service.apply_plan(db, acct, s.ApplyPlan(account_id=acct.id, plan_id=draft["id"],
                version=1, approved_version=0, digest=draft["digest"],
                review_digest=check["review_digest"],
                idempotency_key="apply-" + "".join(creation_order) + label))
            created[label] = draft["id"]
    return terminal, created


@pytest.mark.parametrize("creation_order", [("A", "B"), ("B", "A")])
def test_cross_plan_exit_precedes_add_and_suppresses_covered_add(
        database, account_id, tmp_path, creation_order, monkeypatch):
    terminal, created = _cross_plan_plans(database, account_id, tmp_path, creation_order)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09610")
        subscribed = []
        original_submit = service.submit_command

        def capture(db_, acct_, q, **kw):
            subscribed.append((q.plan_id, q.step_id))
            return original_submit(db_, acct_, q, **kw)

        monkeypatch.setattr(service, "submit_command", capture)
        management.tick(db, acct)
        assert len(subscribed) == 1 and subscribed[0] == (created["B"], "flat")
        cmd = db.scalar(select(m.Command).where(m.Command.plan_id == created["B"]))
        assert cmd.plan_id == created["B"] and cmd.payload["action"] == "close"
        plan_a = db.get(m.Plan, created["A"])
        assert db.get(m.ConditionState, (plan_a.id, plan_a.approved_version, "add")) \
            .evidence["reason"] == "REDUCTION_PRIORITY"
        assert sum(c.payload["action"] == "open"
                   for c in db.scalars(select(m.Command))) == 2
    terminal.close()


def _same_plan_add_state(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "full-transfer.db", snapshot().model_dump())
    body = deepcopy(steps())
    body = [body[0], dict(body[2], requires_break_even=False,
        condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.09610"),
        intent={**body[2]["intent"], "price": "1.09600", "sl": "1.09800", "lots": "0.05"})]
    initial_spec = dict(spec(), schema_version=2, steps=body, add_deadline=now_ms() + 240_000,
                        max_adds=1, group_budget_usd="60")
    with database.begin() as db:
        acct = service.account(db, account_id)
        request = prepare(db, acct, initial_spec)
        service.apply_plan(db, acct, request.model_copy(update={"confirm_entry": True,
            "idempotency_key": "open-add"}))
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.09610")
        management.tick(db, acct)
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        members = positions.list_positions(db, acct, s.PositionQuery(account_id=acct.id))["items"]
        assert len(members) == 2
        source = db.get(m.Plan, request.plan_id)
        rules = []
        for index, item in enumerate(members):
            tier = steps()[1]
            tier.pop("after")
            tier["id"] = f"guard{index}"
            tier["intent"]["position_step"] = f"p{index}"
            tier["condition"] = dict(kind="at_or_above", source="mt4_r_v1", threshold="5")
            rules.append(tier)
        return terminal, {
            "members": members, "source": source, "rules": rules,
            "takeover": {f"p{i}": dict(plan_id=item["manager_plan_id"],
                version=item["managed_version"], generation=item["generation"])
                for i, item in enumerate(members)},
            "positions": {f"p{i}": item["position_id"] for i, item in enumerate(members)},
        }


def test_full_same_plan_holding_batch_transfer_flow(database, account_id, tmp_path):
    terminal, state = _same_plan_add_state(database, account_id, tmp_path)
    try:
        with database.begin() as db:
            acct = service.account(db, account_id)
            from alerts.trading.handoff import release_review
            preview = release_review(db, acct, s.PlanQuery(account_id=acct.id,
                plan_id=state["source"].id))
            assert len(preview["items"]) == 2
            transfer = dict(spec(), schema_version=2, positions=state["positions"],
                            takeover=state["takeover"], steps=state["rules"])
            request = prepare(db, acct, transfer)
            result = service.apply_plan(db, acct, request)
            assert len(result["managed_positions"]) == 2
            active = list(db.scalars(select(m.Assignment).where(m.Assignment.ended_at.is_(None))))
            assert len(active) == 2 and {a.plan_id for a in active} == {request.plan_id}
    finally:
        terminal.close()


def test_rejected_pre_dispatch_exit_allows_release_but_unknown_still_blocks(
        database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "pre-dispatch-exit.db", snapshot().model_dump())
    try:
        q = open_once(database, account_id, terminal)
        with database.begin() as db:
            acct = service.account(db, account_id)
            service.apply_plan(db, acct, q)
            body = deepcopy(db.get(m.Revision, (q.plan_id, 2)).spec)
            half = next(step for step in body["steps"] if step["module"] == "exit")
            body["steps"] = [body["steps"][0], half]
            saved = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, plan_id=q.plan_id,
                expected_version=2, idempotency_key="single-exit", spec=body))
            review = service.preview(db, acct, db.get(m.Plan, q.plan_id))
            assert review["issues"] == []
            service.apply_plan(db, acct, q.model_copy(update=dict(version=3, approved_version=2,
                digest=saved["digest"], review_digest=review["review_digest"],
                idempotency_key="apply-single-exit")))
            quote(acct, "1.09400")
            management.tick(db, acct)
            cmd = db.scalar(select(m.Command).where(m.Command.step_id == "half"))
            assert cmd and cmd.state == "accepted"
        with database.begin() as db:
            acct = service.account(db, account_id)
            _quote_raw(acct, "1.09370", "1.09420")
            assert bridge.dispatch(db, acct, 1) is None
            cmd = db.get(m.Command, cmd.id)
            assert cmd.state == "rejected" and cmd.generation is None
            assert cmd.result["code"] == "SPREAD_LIMIT"
            service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=q.plan_id,
                version=3, control="stop_management", idempotency_key="stop"))
            from alerts.trading.handoff import release_review
            preview = release_review(db, acct, s.PlanQuery(account_id=acct.id, plan_id=q.plan_id))
            assert preview["items"][0]["ticket"] == acct.snapshot["orders"][0]["ticket"]
        # An unknown receipt on the same signal must still freeze release.
        from alerts.trading.handoff import release_review
        with database.begin() as db:
            acct = service.account(db, account_id)
            cmd = db.get(m.Command, cmd.id)
            cmd.state, cmd.generation = "unknown", 1
            with pytest.raises(CapabilityError) as err:
                release_review(db, acct, s.PlanQuery(account_id=acct.id, plan_id=q.plan_id))
            assert err.value.code == "RECONCILIATION_REQUIRED"
    finally:
        terminal.close()


def test_manual_sl_modify_then_broker_flat_settles_position(database, account_id, tmp_path):
    order = external_order("81")
    order["open_time"] = order["broker_time"]
    clock = int(datetime(2026, 12, 15, 10, 15, tzinfo=timezone.utc).timestamp())
    base = snapshot().model_dump()
    base.update(orders=[order], broker_clock=clock)
    terminal = MockTerminal(tmp_path / "manual-close.db", base)
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**terminal.snapshot(), "sequence": acct.sequence}
        adoption = prepare(db, acct, external_spec([order]))
        service.apply_plan(db, acct, adoption)
        item, = positions.list_positions(db, acct, s.PositionQuery(account_id=acct.id))["items"]
        manual_intent = dict(action="modify", symbol="EURUSD", rule_version="v1",
            ticket=order["ticket"], expected_order_hash=order_hash(order), sl="1.10200",
            max_spread="0.001", max_deviation="0.001", max_loss_usd="100")
        draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="manual-sl", spec=dict(spec(), steps=[{"id": "manual", "intent": manual_intent}])))
        query = s.ApprovePlan(account_id=acct.id, plan_id=draft["id"], version=1,
            digest=draft["digest"], idempotency_key="approve-manual-sl")
        check = service.preview(db, acct, db.get(m.Plan, draft["id"]))
        service.approve_plan(db, acct, query.model_copy(update={"impact_digest": check["impact_digest"]}))
        service.submit_command(db, acct, s.SubmitCommand(account_id=acct.id, plan_id=draft["id"],
            version=1, step_id="manual", idempotency_key="manual-sl-command"))
    roundtrip(database, account_id, terminal)
    with database.begin() as db:
        legs = list(db.scalars(select(m.PositionOrder)))
        assert any(leg.facts.get("action") == "modify" for leg in legs)
        pos = db.scalar(select(m.Position))
        assert pos.status == "open" and Decimal(pos.remaining_lots) == Decimal("0.10")
        acct = service.account(db, account_id)
        snap = terminal.snapshot()
        live = snap["orders"][0]
        closed = {**live, "status": "closed", "lots": "0.10",
                  "broker_time": "2026-12-15 12:00:00", "close_price": "1.10200",
                  "profit": "0", "commission": "0", "swap": "0"}
        snap.update(orders=[], history=[closed], sequence=acct.sequence + 1,
                    captured_at=now_ms())
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        pos = db.scalar(select(m.Position))
        assert pos.status == "closed" and Decimal(pos.remaining_lots) == 0
        assert not db.scalar(select(m.Assignment).where(m.Assignment.ended_at.is_(None)))
        management.tick(db, acct)
        assert db.get(m.Plan, adoption.plan_id).state == "completed"
        syncs = len(list(db.scalars(select(m.Event).where(
            m.Event.kind == "position_closed_by_broker"))))
        assert syncs == 1
        snap["sequence"] = acct.sequence + 1
        snap["captured_at"] = now_ms()
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        assert len(list(db.scalars(select(m.Event).where(
            m.Event.kind == "position_closed_by_broker")))) == 1
        # Evidence gap keeps the position open for reconciliation.
    with database.begin() as db:
        acct = service.account(db, account_id)
        # A fresh adopted position without complete history is not settled.
        order2 = external_order("82")
        order2["open_time"] = order2["broker_time"]
        acct.snapshot = {**acct.snapshot, "orders": [order2]}
        adoption2 = prepare(db, acct, external_spec([order2]))
        service.apply_plan(db, acct, adoption2)
        pos2 = db.scalar(select(m.Position).where(m.Position.ticket == "82"))
        snap2 = {**terminal.snapshot(), "orders": [], "history": [{
            **order2, "status": "closed", "lots": "0.05",
            "broker_time": "2026-12-15 11:00:00"}], "sequence": acct.sequence + 1,
            "captured_at": now_ms(), "broker_clock": clock}
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap2))
        assert db.get(m.Position, pos2.id).status == "open"
    terminal.close()


def test_late_pre_takeover_realized_profit_stays_out_of_group_and_plan(database, account_id, tmp_path):
    order = external_order("91")
    order["open_time"] = order["broker_time"]
    clock = int(datetime(2026, 12, 15, 11, 30, tzinfo=timezone.utc).timestamp())
    base = snapshot().model_dump()
    base.update(orders=[order], broker_clock=clock)
    terminal = MockTerminal(tmp_path / "boundary.db", base)
    before = {**order, "status": "closed", "lots": "0.05", "broker_time": "2026-12-15 11:00:00",
              "close_price": "1.10100", "profit": "10", "commission": "0", "swap": "0"}
    after = {**order, "status": "closed", "lots": "0.10", "broker_time": "2026-12-15 12:00:00",
             "close_price": "1.09800", "profit": "20", "commission": "0", "swap": "0"}
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**terminal.snapshot(), "sequence": acct.sequence}
        adoption = prepare(db, acct, external_spec([order]))
        service.apply_plan(db, acct, adoption)
        snap = terminal.snapshot()
        snap.update(orders=[], history=[before, after], sequence=acct.sequence + 1,
                    captured_at=now_ms(), broker_clock=clock)
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        pos = db.scalar(select(m.Position))
        assert pos.status == "closed"
        group = positions.get_group(db, acct, s.GroupQuery(account_id=acct.id, group_id=pos.group_id))
        assert Decimal(group["net"]) == Decimal("20")
        assert group["realized_count"] == 1 and group["quantity_complete"]
        history = plan_history.history(db, acct, s.PlanHistoryQuery(account_id=acct.id))
        item = next(entry for entry in history["items"] if entry["plan_id"] == adoption.plan_id)
        assert Decimal(item["net"]) == Decimal("20") and item["order_count"] == 1
        raw = pnl(db, acct, s.ArchiveQuery(account_id=acct.id, group="closed"))
        assert Decimal(raw["total"]) == Decimal("30")
    terminal.close()


@pytest.mark.parametrize("case", ["same_second", "missing_boundary"])
def test_takeover_boundary_ambiguity_requires_review(database, account_id, tmp_path, case):
    order = external_order("92")
    order["open_time"] = order["broker_time"]
    clock = int(datetime(2026, 12, 15, 11, 30, tzinfo=timezone.utc).timestamp())
    base = snapshot().model_dump()
    base.update(orders=[order], broker_clock=clock)
    terminal = MockTerminal(tmp_path / f"ambiguous-{case}.db", base)
    closed = {**order, "status": "closed", "lots": "0.10",
              "broker_time": "2026-12-15 11:30:00" if case == "same_second" else "2026-12-15 12:00:00",
              "close_price": "1.10100", "profit": "10", "commission": "0", "swap": "0"}
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = {**terminal.snapshot(), "sequence": acct.sequence}
        adoption = prepare(db, acct, external_spec([order]))
        service.apply_plan(db, acct, adoption)
        if case == "missing_boundary":
            leg = db.scalar(select(m.PositionOrder))
            leg.facts = {key: value for key, value in leg.facts.items()
                         if key != "broker_boundary"}
            db.flush()
        snap = terminal.snapshot()
        snap.update(orders=[], history=[closed], sequence=acct.sequence + 1,
                    captured_at=now_ms(), broker_clock=clock)
        bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
        pos = db.scalar(select(m.Position))
        assert pos.status == "open" and Decimal(pos.remaining_lots) == Decimal("0.10")
        history = plan_history.history(db, acct, s.PlanHistoryQuery(account_id=acct.id))
        assert history["coverage"]["ambiguous_orders"] >= 1
    terminal.close()


def test_apply_same_approved_version_is_business_conflict(database, account_id, tmp_path):
    terminal = MockTerminal(tmp_path / "reapply.db", snapshot().model_dump())
    q = open_once(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        first = service.idempotent(db, acct, q, service.apply_plan)
        assert first["approved_version"] == 2
        states = len(list(db.scalars(select(m.ConditionState))))
        commands = len(list(db.scalars(select(m.Command))))
        assert service.idempotent(db, acct, q, service.apply_plan) == first
        assert len(list(db.scalars(select(m.ConditionState)))) == states
        assert len(list(db.scalars(select(m.Command)))) == commands
        second = q.model_copy(update={"approved_version": 2,
                                      "idempotency_key": "new-key-same-version"})
        with pytest.raises(CapabilityError) as err:
            service.apply_plan(db, acct, second)
        assert err.value.code == "PLAN_NOT_AMENDABLE"
        plan = db.get(m.Plan, q.plan_id)
        review = service.preview(db, acct, plan)
        assert review["issues"] == ["PLAN_NOT_AMENDABLE"]
        assert len(list(db.scalars(select(m.ConditionState)))) == states
        assert len(list(db.scalars(select(m.Command)))) == commands
    terminal.close()
