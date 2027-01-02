from alerts.simulation.verdict import summarize


def test_verdict_never_promotes_missing_or_skipped_cases():
    statuses = ["passed", "not_triggered", "unknown", "failed"]
    assert summarize([])["verdict"] == "empty"
    for i, status in enumerate(statuses):
        report = summarize(
            [{"outcome": key} for key in statuses[: i + 1]]
            + [{"outcome": "excluded", "reason": "No TP"}]
        )
        assert report["verdict"] == status
        assert report["applicable"] == i + 1
        assert report["excluded"] == 1


def test_current_snapshot_restores_ticket_identity_and_nullable_expiry(monkeypatch):
    from alerts.config import settings
    from alerts.trading.schemas import PlanSpec

    for key in (
        "oms_watch_accounts",
        "oms_touch_accounts",
        "oms_trend_pending_accounts",
        "oms_ticket_terms",
    ):
        monkeypatch.setattr(settings, key, getattr(settings, key))
    monkeypatch.setattr(settings, "database_url", "sqlite://")
    for held in (False, True):
        from alerts.simulation.example import HOUR, START, example
        from alerts.simulation.market import Tape, synthetic_snapshot

        t = Tape(START - 6 * HOUR)
        for at in range(t.at, START + 1, 60000):
            t.advance(at)
            t.quote("EURUSD", "1.10000", "1.10010")
        snap = synthetic_snapshot(t)
        account = {
            k: snap[k]
            for k in (
                "balance",
                "equity",
                "free_margin",
                "pending_gtc_v1",
                "file_pending_gtc_v1",
                "ticket_identity_v1",
                "file_ticket_identity_v1",
                "pending_fill_identity_v1",
                "trading_allowed",
                "broker_credit",
                "closed_net",
                "pending_expiry_v1",
                "split_pending_expiry_v1",
                "pending_expiry_receipt_v1",
            )
        }
        data = dict(
            at=START,
            bars=t.closed("EURUSD", "H1", START),
            contract=snap["instruments"][0],
            terms={},
            spec=example(True),
            quote=t.quotes["EURUSD"],
            source={"timeframe": "H1"},
            account=account,
        )
        data["spec"]["steps"][0]["condition"]["signal"].update(
            composite_id="synthetic-source", revision_id="v-other"
        )
        from decimal import Decimal

        from alerts.simulation.freeze import freeze, stamp
        from alerts.simulation.jobs import Request
        from alerts.simulation.scenarios import exercise, m, scenario

        with scenario(data) as r:
            r.initialize()
            if held:
                r.move(Decimal("1.10200"), entry=True)
            with r.factory.begin() as db:
                acct = db.query(m.Account).one()
                row = db.query(m.Plan).one()
                q = Request(
                    account_id=acct.id,
                    plan_id=row.id,
                    version=1,
                    snapshot=stamp(acct),
                    origin="current",
                    idempotency_key="q",
                )
                command = db.query(m.Command).first()
                command.request_id = "private-client-request"
                command.result = {**command.result, "unexpected": "private-extension"}
                sample = freeze(db, acct, q)
                from alerts.trading import managed_exit
                from alerts.trading.domain import fail

                with monkeypatch.context() as patch:

                    def wait_for_close(*args, **kwargs):
                        fail("ANALYSIS_INPUT_PENDING", "等待最新收盘 K 线确认")

                    patch.setattr(managed_exit, "trend_window", wait_for_close)
                    if held:
                        patch.setattr(managed_exit, "candles_covering", wait_for_close)
                        isolated = freeze(db, acct, q)
                        assert not isolated["missing"] and isolated["bars"] == []
                    else:
                        assert freeze(db, acct, q)["missing"] == [
                            "EURUSD H1 · 等待最新收盘 K 线确认"
                        ]
                snap = acct.snapshot
                extra = dict(snap["orders"][0], ticket="foreign-ticket")
                acct.snapshot = dict(snap, orders=[*snap["orders"], extra])
                reserved = freeze(db, acct, q)
                assert "foreign-ticket" not in str(reserved)
                assert reserved["reserved_slots"] == 1
                assert Decimal(reserved["reserved_risk"]) > 0
                acct.snapshot = snap
                assert "private-" not in str(sample["current"])
                db.add(m.Grant(agent_id="mobile-session", account_id=acct.id, write=False))
            if held:
                check_job(monkeypatch, r, q)
                check_candidate(r, q)

        assert not sample["missing"]
        assert PlanSpec.model_validate(sample["spec"]).expires_at is None
        for code in ("Q04", "Q05", "Q06") if held else ("Q02", "Q04", "Q05", "Q06"):
            with scenario(sample) as copied:
                result = exercise(copied, code)
                assert result["outcome"] == "passed", result
                assert copied.trace[-1]["state"] == ("active" if code == "Q02" else "completed")


def check_job(monkeypatch, r, q):
    import pytest
    from alerts.capabilities.context import CapabilityError
    from alerts.simulation import jobs
    from alerts.trading import models as m

    queued = []
    monkeypatch.setattr(jobs.POOL, "submit", lambda fn, key: queued.append((fn, key)))
    ctx = jobs.MOBILE
    assert (
        jobs.submit(ctx, q.model_copy(update={"mode": "check"}))["stamp"] == q.snapshot.model_dump()
    )
    assert not queued
    stale = q.model_copy(
        update={"mode": "check", "snapshot": q.snapshot.model_copy(update={"sequence": -1})}
    )
    with pytest.raises(CapabilityError, match="当前快照"):
        jobs.submit(ctx, stale)
    added = jobs.submit(ctx, q)
    assert added["status"] == "queued"
    assert jobs.submit(ctx, q) == added
    assert len(queued) == 1
    fn, run_id = queued.pop()
    fn(run_id)
    query = jobs.Query(account_id=q.account_id, run_id=run_id)
    report = jobs.read(ctx, query)
    assert report["status"] == "completed", report
    assert report["verdict"] == "passed", report
    assert jobs.listing(ctx, jobs.Listing(account_id=q.account_id))["items"][0]["run_id"] == run_id
    assert (
        jobs.read(ctx, query.model_copy(update={"scenario": "Q04"}))["evidence"][-1]["state"]
        == "completed"
    )
    with r.factory.begin() as db:
        from alerts.simulation import retention

        row = db.get(m.Validation, run_id)
        assert row.frozen
        retention.collect(db, row.created_at + retention.INPUT_TTL)
        assert not row.frozen and row.report["input_expired"]
        assert any(c["evidence"] for c in row.report["cases"])
        retention.collect(db, row.created_at + retention.TRACE_TTL)
        assert row.report["trace_expired"] and not any(c["evidence"] for c in row.report["cases"])
        assert row.report["verdict"] == "passed"
        assert db.query(m.Plan).one().state == "active"
        db.delete(db.get(m.Grant, (ctx.agent_id, q.account_id)))
    with pytest.raises(CapabilityError):
        jobs.read(ctx, query)


def test_oracle_rounding_and_corrupt_splits():
    from decimal import Decimal

    from alerts.simulation.expectations import projection, split_matches

    bars = [dict(start=n, end=n + 1, source_confirmed=True) for n in range(5)]
    signal = dict(
        points=[dict(start=0, price="1.10000"), dict(start=3, price="1.10001")], direction="above"
    )
    assert projection(signal, bars, Decimal("0.00001"))["price"] == "1.10002"
    signal["direction"] = "below"
    assert projection(signal, bars, Decimal("0.00001"))["price"] == "1.10001"
    rule = dict(lot_min="0.01", lot_max="10", lot_step="0.01")
    for lots, parts, sizes, ok in [
        ("0.05", 3, [1, 2, 2], True),
        ("0.02", 3, [1, 1], True),
        ("0.05", 3, [1, 1, 3], False),
        ("0.03", 3, [1, 1, 1, 1], False),
        ("0.1", 10, [1] * 10, True),
        ("0.1", 1, [10], True),
    ]:
        orders = [dict(ticket=str(i), lots=str(Decimal(n) / 100)) for i, n in enumerate(sizes)]
        assert split_matches(orders, Decimal(lots), parts, rule) == ok


def test_execution_slots_shared_and_released(monkeypatch):
    import pytest
    from alerts.simulation import sandbox

    def nested(n):
        if n == 1:
            with pytest.raises(sandbox.Busy):
                sandbox.execute(2)
            return True
        return sandbox.execute(n + 1)

    monkeypatch.setattr(sandbox, "_execute", nested)
    assert sandbox.execute(0)
    assert sandbox.execute(0)


def check_candidate(r, q):
    from alerts.simulation.freeze import freeze
    from alerts.simulation.scenarios import exercise, scenario
    from alerts.trading import models as m
    from alerts.trading import schemas as s
    from alerts.trading import service

    with r.factory.begin() as db:
        acct = db.get(m.Account, q.account_id)
        plan = db.get(m.Plan, q.plan_id)
        approved = db.get(m.Revision, (plan.id, 1)).spec
        base = approved["steps"][0]["intent"]
        params = {
            k: base[k]
            for k in ("symbol", "rule_version", "max_loss_usd", "max_spread", "max_deviation")
        }
        positions = {f"p{i}": p.id for i, p in enumerate(db.query(m.Position))}
        rules = dict(
            title="protection",
            schema_version=2,
            positions=positions,
            management_end="until_flat",
            expires_at=None,
            notify_ntfy=True,
            max_account_risk_usd="400",
            steps=[
                dict(
                    id="target_" + key,
                    module="protection",
                    condition=dict(kind="immediate"),
                    intent=dict(**params, action="modify", position_step=key, tp="1.10900"),
                )
                for key in positions
            ],
        )
        service.save_plan(
            db,
            acct,
            s.SavePlan(
                account_id=acct.id,
                plan_id=plan.id,
                expected_version=1,
                idempotency_key="save-new",
                spec=rules,
            ),
        )
        data = freeze(db, acct, q.model_copy(update={"candidate_version": 2}))
        assert not data["missing"]
    from alerts.simulation.faults import exercise_fault

    with scenario(data) as copied:
        copied.initialize(apply=False)
        result = exercise_fault(copied, "F12")
        assert result["outcome"] == "passed", result
    with scenario(data) as copied:
        result = exercise(copied, "Q06")
        assert result["outcome"] == "passed", result
        assert {o["close_price"] for o in copied.trace[-1]["orders"]} == {"1.10900"}
    with r.factory.begin() as db:
        assert db.get(m.Plan, q.plan_id).approved_version == 1
        assert not db.get(m.Revision, (q.plan_id, 2)).approved_at
        assert {o["tp"] for o in db.get(m.Account, q.account_id).snapshot["orders"]} == {"1.10800"}


def test_fault_suite_reuses_isolated_runner():
    from alerts.simulation.faults import FAULTS
    from alerts.simulation.sandbox import execute
    from alerts.simulation.verdict import SCENARIOS

    from scripts.oms_validate import exit_code

    report = execute(dict(action="fixture", buy=False, fault=True))
    assert exit_code(report) == 0, [
        (c["code"], c["reason"]) for c in report["cases"] if c["outcome"] != "passed"
    ]
    cases = {c["code"]: c for c in report["cases"]}
    assert set(cases) == set(SCENARIOS) | set(FAULTS)
    assert cases["F12"]["outcome"] == "excluded"
    assert all(c["evidence"] for code, c in cases.items() if code != "F12")
    assert exit_code(dict(report, verdict="failed")) == 1
    assert exit_code(dict(report, verdict="unknown")) == 2


def test_joint_competition_and_gap_are_separate():
    from decimal import Decimal

    from alerts.simulation.sandbox import execute

    from scripts.oms_validate import exit_code

    report = execute({"action": "joint_fixture"})
    assert exit_code(report) == 1, report.get("error")
    cases = {c["code"]: c for c in report["cases"]}
    assert cases["L04"]["outcome"] == "passed", cases["L04"]["reason"]
    assert "1 份因风险额度受限未派发" in cases["L04"]["reason"]
    initial = cases["L04"]["evidence"][0]
    blocked = initial["risk_blocks"]
    assert initial["solo_counts"] == {key: 3 for key in blocked}
    assert list(blocked.values()) == ["GROUP_RISK_LIMIT"]
    assert set(blocked) == set(initial["plans"]) - {o["plan_id"] for o in initial["orders"]}
    assert cases["L05"]["outcome"] == "passed"
    assert cases["L07"]["outcome"] == "failed"
    rolled = cases["L04"]["evidence"][1]
    assert len(rolled["plans"]) == 5 and len(rolled["orders"]) == 12
    assert {o["symbol"] for o in rolled["orders"]} == {"EURUSD", "USDCAD"}
    assert Decimal(rolled["risk"]) == Decimal("24.90")
    assert Decimal(cases["L07"]["evidence"][-1]["risk"]) == Decimal("25.20")
    assert cases["L05"]["evidence"][1]["unresolved"] == 1
    assert cases["L05"]["evidence"][-1]["unresolved"] == 0


def test_joint_partial_batch_cannot_prove_competition():
    from alerts.simulation.joint import fixture, full_entry

    member = fixture()["members"][0]
    orders = [dict(ticket=str(i), status="pending", lots="0.01", symbol="EURUSD") for i in range(3)]
    assert full_entry(member, orders)
    assert not full_entry(member, orders[:-1])
    assert not full_entry(member, [])


def test_snapshot_refresh_requires_same_management_and_ticket_state():
    from alerts.simulation.freeze import compatible, stamp
    from alerts.simulation.jobs import Stamp
    from alerts.trading import models as m
    from alerts.trading.validation_stamp import validation_guard
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine("sqlite://")
    for table in (m.Plan, m.Revision, m.PlanControl, m.Assignment, m.Command):
        table.__table__.create(engine)
    order = dict(
        ticket="one",
        symbol="EURUSD",
        order_type="buy",
        lots="0.01",
        open_price="1.10",
        sl="1.09",
        tp="1.12",
        status="position",
        broker_time="1",
    )
    acct = m.Account(
        id="isolated",
        enabled=True,
        sequence=4,
        generation=2,
        snapshot=dict(captured_at=5000, gateway_workflow=14, orders=[order]),
    )
    with Session(engine) as db:
        db.add(m.Plan(id="plan", account_id=acct.id, state="active", version=2, approved_version=1))
        control = m.PlanControl(account_id=acct.id, plan_id="plan", sequence=1, facts={})
        db.add(control)
        db.add(
            m.Revision(
                account_id=acct.id,
                plan_id="plan",
                version=1,
                digest="test",
                spec={"steps": [{"intent": {"symbol": "USDCAD"}}]},
            )
        )
        db.add(m.Plan(id="old", account_id=acct.id, state="direct", version=1, approved_version=1))
        db.add(
            m.Revision(
                account_id=acct.id,
                plan_id="old",
                version=1,
                digest="direct",
                spec={"steps": [{"intent": {"symbol": "BTCUSD"}}]},
            )
        )
        acct.snapshot["instruments"] = [
            dict(symbol=k, margin_per_lot="5") for k in ("BTCUSD", "EURUSD", "USDCAD")
        ]
        exact = Stamp(**stamp(acct))
        guarded = Stamp(**stamp(acct), guard=validation_guard(db, acct))
        acct.sequence += 1
        acct.snapshot.update(captured_at=6000, quotes={"EURUSD": {"bid": "1.101"}})
        order["profit"] = "1"
        assert not compatible(db, acct, exact)
        assert compatible(db, acct, guarded)
        for contract in acct.snapshot["instruments"]:
            contract["margin_per_lot"] = "6"
            assert compatible(db, acct, guarded) == (contract["symbol"] == "BTCUSD")
            contract["margin_per_lot"] = "5"
        for key in ("ticket", "lots", "sl", "tp", "status"):
            prior = order[key]
            order[key] = "changed"
            assert not compatible(db, acct, guarded)
            order[key] = prior
        for key, value in (
            ("instruments", [{"stop_distance": "1", "trade_allowed": False}]),
            ("broker_halts", ["EURUSD"]),
            ("gateway_workflow", 13),
            ("pending_gtc_v1", True),
            ("reconcile_next_snapshot", True),
        ):
            original = dict(acct.snapshot)
            acct.snapshot[key] = value
            assert not compatible(db, acct, guarded)
            acct.snapshot = original
        control.facts = {"scope_version": 2}
        assert not compatible(db, acct, guarded)
        control.facts = {}
        control.sequence += 1
        assert not compatible(db, acct, guarded)
        control.sequence -= 1
        assert compatible(db, acct, guarded)
        acct.generation += 1
        assert not compatible(db, acct, guarded)
        acct.generation -= 1
        acct.snapshot["captured_at"] = 35001
        assert not compatible(db, acct, guarded)
        acct.snapshot["captured_at"] = 7000
        db.add(
            m.Assignment(
                account_id=acct.id, position_id="pos", generation=1, plan_id="plan", version=1
            )
        )
        assert not compatible(db, acct, guarded)
    engine.dispose()
