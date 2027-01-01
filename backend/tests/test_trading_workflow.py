from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import models as m
from alerts.trading import workflow
from alerts.trading.workflow_actions import WORKFLOW_FORMAT
from sqlalchemy import event
from test_trading_commands import snapshot
from test_trading_mcp import trading_client as trading_client


def seed(db, count):
    snap = snapshot().model_dump(mode="json")
    acct = m.Account(identity=snap["identity"], snapshot=snap, observed_at=snap["captured_at"], token_hash="sample", enabled=True)
    db.add(acct)
    db.flush()
    for n in range(count + 2):
        state = (
            "archived"
            if n == count
            else "direct"
            if n > count
            else ("draft", "active", "completed")[n % 3]
        )
        p = m.Plan(
            account_id=acct.id,
            state=state,
            version=1,
            approved_version=None if state == "draft" else 1,
        )
        db.add(p)
        db.flush()
        if state == "completed":
            db.add(m.Event(account_id=acct.id, plan_id=p.id, source_key=f"closed:{n}",
                           kind="plan_completed", payload={"ticket": str(n)}))
        db.add(
            m.Revision(
                account_id=acct.id,
                plan_id=p.id,
                version=1,
                digest="a" * 64,
                spec={"title": "test", "steps": [], "expires_at": snap["captured_at"] + 100000},
            )
        )
    db.flush()
    return acct


def test_plan_creation_time_survives_revision(database):
    with database.begin() as db:
        acct = seed(db, 1)
        plan = db.query(m.Plan).filter_by(account_id=acct.id, state="draft").one()
        first = db.get(m.Revision, (plan.id, 1))
        first.created_at = 1700000000000
        plan.version = 2
        db.add(m.Revision(account_id=acct.id, plan_id=plan.id, version=2, digest="b" * 64,
                          spec=first.spec, created_at=1700000100000))
        db.flush()
        assert workflow.page(db, acct)["plans"][0]["workflow"]["created_at"] == first.created_at


@pytest.mark.parametrize("count", [20, 47, 500])
def test_summary_paging(database, count):
    with database.begin() as db:
        acct = seed(db, count)
        reads = []
        event.listen(
            db.connection(), "before_cursor_execute", lambda c, cur, sql, *args: reads.append(sql)
        )
        first = workflow.page(db, acct)
        assert len(reads) <= 12
        assert len(first["plans"]) == 20
        assert sum(first["page"]["counts"].values()) == count
        assert len({p["workflow"]["group"] for p in first["plans"]}) == 3
        ids = {p["id"] for p in first["plans"]}
        combined = set(ids)
        for group, mark in first["page"]["group_cursors"].items():
            while mark:
                part = workflow.page(db, acct, cursor=mark, group=group, limit=100)
                for item in part["plans"]:
                    assert item["workflow"]["group"] == group and item["id"] not in combined
                    combined.add(item["id"])
                mark = part["page"]["cursor"]
        assert len(combined) == count
        cursor = first["page"]["cursor"]
        while cursor:
            data = workflow.page(db, acct, cursor=cursor, limit=100)
            ids.update(p["id"] for p in data["plans"])
            cursor = data["page"]["cursor"]
        assert len(ids) == count
        if count > 20:
            db.get(m.Plan, first["plans"][0]["id"]).state = "archived"
            db.flush()
            with pytest.raises(CapabilityError, match="列表"):
                workflow.page(db, acct, cursor=first["page"]["cursor"])


@pytest.mark.parametrize(
    "state,phase",
    [
        ("draft", "review"),
        ("approved", "start"),
        ("paused_entries", "paused"),
        ("expired", "expired"),
        ("transferred", "transferred"),
        ("released", "released"),
        ("completed", "completed"),
    ],
)
def test_phase_and_unknown_precedence(state, phase):
    p = SimpleNamespace(state=state, version=1, approved_version=None if state == "draft" else 1)
    assert workflow.classify(p, {}, [], [], [], False, False)[1] == phase
    assert workflow.classify(p, {}, ["unknown"], [], [], False, False)[1] == "unknown"


def test_combined_activation_and_recovery(trading_client, database, monkeypatch):
    from alerts.trading import entry_preparation
    from test_trading_entry_modes import pending_spec

    client, aid = trading_client
    client.cookies.set("session", "browser")
    headers = {
        "X-CSRF-Token": "csrf",
        "X-OMS-Workflow": "1",
        "X-OMS-Entry": "2",
        "X-OMS-Scale": "1",
        "X-OMS-Exit": "2",
    }

    def post(endpoint, body):
        return client.post("/api/trading/" + endpoint, headers=headers, json=body)

    creation = dict(account_id=aid, expected_version=0, spec=pending_spec(), idempotency_key="new")
    draft = post("plans", creation).json()
    assert post("requests/lookup", creation).json()["plan_id"] == draft["id"]
    ref = dict(account_id=aid, plan_id=draft["id"])
    reviewed = post("preview-entry", ref).json()
    activation = reviewed["activation"]
    body = dict(
        **ref,
        token=activation["token"],
        expires=activation["expires"],
        version=1,
        digest=draft["digest"],
        idempotency_key="once",
    )
    path = f"plans/{draft['id']}/approve-and-start"
    assert post(path, dict(body, expires=1)).status_code == 409
    with monkeypatch.context() as patch:

        def interrupt(*args):
            raise CapabilityError("FAIL", "fail after approval")

        patch.setattr(entry_preparation, "start", interrupt)
        assert post(path, body).status_code == 409
    with database.begin() as db:
        assert db.get(m.Plan, draft["id"]).approved_version is None
        assert not db.query(m.Event).filter_by(kind="plan_approved").count()
    assert not post("requests/lookup", body).json()["found"]
    first = post(path, body)
    assert first.status_code == 200, first.text
    assert first.json()["state"] == "active"
    assert post("requests/lookup", body).json()["found"]
    assert post(path, body).json() == first.json()
    assert post(path, dict(body, idempotency_key="twice")).status_code == 409
    assert post(path, dict(body, expires=2)).status_code == 409
    with database.begin() as db:
        assert db.query(m.Event).filter_by(kind="plan_approved").count() == 1
        assert db.query(m.Event).filter_by(kind="plan_control").count() == 1
        assert db.query(m.Command).count() == 0
    result = client.get("/api/trading/plans/summary", params=dict(account_id=aid), headers=headers)
    assert result.json()["page"]["watching_total"] == 1
    new = post(
        "plans",
        dict(
            **ref,
            expected_version=1,
            spec=dict(pending_spec(), title="replacement"),
            idempotency_key="edit",
        ),
    )
    assert new.status_code == 200, new.text
    reviewed = post("preview-entry", ref).json()
    assert not reviewed["issues"], reviewed
    token = reviewed["activation"]
    request = dict(
        body,
        version=2,
        digest=new.json()["digest"],
        expires=token["expires"],
        token=token["token"],
        idempotency_key="new-watch",
    )
    with database.begin() as db:
        db.add(
            m.ConditionState(
                plan_id=draft["id"], version=1, step_id="entry", evidence={"triggered": True}
            )
        )
    assert post(path, request).status_code == 409
    with database.begin() as db:
        assert db.get(m.Plan, draft["id"]).approved_version == 1
        db.delete(db.get(m.ConditionState, (draft["id"], 1, "entry")))
    result = post(path, request)
    assert result.status_code == 200, result.text
    assert result.json()["approved_version"] == 2


    pause = dict(**ref, control="pause_entries", version=1, idempotency_key="pause-once")
    with database.begin() as db:
        pause["version"] = db.get(m.Plan, draft["id"]).approved_version
    response = post("control", pause)
    assert response.status_code == 200, response.text
    assert post("requests/lookup", pause).json()["operation"] == "control_plan"
    assert post("requests/lookup", dict(pause, control="activate")).status_code == 409
    assert post("control", pause).json() == response.json()


def test_unbounded_management_and_withdrawal(database):
    from alerts.trading import handoff, management, service, workflow_actions
    from alerts.trading import schemas as s
    from test_trading_handoff import external_order, external_spec, prepare
    from test_trading_revisions import quote

    with database.begin() as db:
        acct = seed(db, 0)
        orders = [external_order("20"), external_order("21")]
        acct.snapshot = {**acct.snapshot, "orders": orders}
        acct.observed_at = acct.snapshot["captured_at"]
        acct.sequence = 1
        acct.generation = 1
        body = external_spec(orders)
        body.update(management_end="until_flat", expires_at=None)
        q = prepare(db, acct, body)
        plan = service.apply_plan(db, acct, q)
        assert plan["workflow"]["positions"] == 2
        assert not s.PlanSpec.model_validate(body).management_due(10**15)
        next_body = external_spec(orders)
        next_body.pop("external")
        next_body["positions"] = {
            c["step_id"]: c["evidence"]["position_id"] for c in plan["conditions"]
        }
        candidate = prepare(db, acct, next_body, pid=q.plan_id, version=1)
        w = workflow.read(db, acct, q.plan_id)[0]["workflow"]
        assert (w["group"], w["active_version"], w["candidate_version"]) == ("watching", 1, 2)
        assert {"review", "withdraw"} <= {a["action"] for a in w["actions"] if a["available"]}
        op = s.WorkflowControl(
            account_id=acct.id,
            plan_id=q.plan_id,
            version=2,
            approved_version=1,
            control_seq=0,
            control="withdraw",
            idempotency_key="withdraw",
        )
        withdrawn = workflow_actions.change(db, acct, op)
        assert withdrawn["workflow"]["candidate_version"] is None
        with pytest.raises(CapabilityError, match="撤回"):
            service.apply_plan(db, acct, candidate)
        assert len(handoff.release_review(db, acct, op)["items"]) == 2
        quote(acct, "1.09600")
        management.tick(db, acct)
        cmd = db.query(m.Command).one()
        assert cmd.version == 1 and cmd.expires_at > 0 and cmd.payload["action"] == "modify"


def test_until_flat_does_not_remove_entry_deadline():
    from alerts.trading.schemas import PlanSpec
    from test_trading_entry_modes import pending_spec

    spec = pending_spec()
    spec.update(management_end="until_flat", expires_at=None)
    assert PlanSpec.model_validate(spec).bounded(12345) == 12345
    for patch in (
        {"entry_deadline": None},
        {"steps": spec["steps"][:1]},
        {"management_end": "fixed"},
    ):
        with pytest.raises(ValueError):
            PlanSpec.model_validate({**spec, **patch})


def test_issue_thresholds_and_recurrence(database):
    from alerts.storage import Notification, now_ms
    from alerts.trading.workflow_issues import scan
    from sqlalchemy import select

    with database.begin() as db:
        acct = seed(db, 2)
        pid = db.scalar(select(m.Plan.id).where(m.Plan.state == "active"))
        at = now_ms()
        acct.observed_at = None
        cmd = m.Command(
            account_id=acct.id,
            plan_id=pid,
            version=1,
            request_id="once",
            step_id="start",
            intent_hash="x" * 64,
            state="unknown",
            payload={"action": "open"},
            expires_at=at + 200000,
            updated_at=at,
        )
        db.add(cmd)
        db.flush()

        def notices():
            db.flush()
            return list(db.scalars(select(Notification).where(Notification.kind == "trading")))

        for seconds, n in [(0, 0), (59, 0), (60, 1), (179, 1), (180, 2), (190, 2)]:
            scan(db, acct, at + seconds * 1000)
            assert len(notices()) == n
        cmd.state = "rejected"
        db.flush()
        scan(db, acct, at + 200000)
        assert sum(note.payload.get("resolved_at") == at + 200000 for note in notices()) == 2
        assert [note.payload["title"] for note in notices() if not note.payload.get("resolved_at")] == ["计划需要处理"]
        cmd.state = "unknown"
        cmd.updated_at = at + 210000
        db.flush()
        scan(db, acct, at + 270000)
        assert len(notices()) == 4


def test_slow_account_isolated(monkeypatch):
    from threading import Event

    from alerts.trading import worker

    stop = Event()
    reached = Event()

    def evaluate(ident, sample):
        if ident == "slow":
            assert reached.wait(3)
        else:
            reached.set()
            stop.set()

    monkeypatch.setattr(worker, "active_accounts", lambda: ["slow", "normal"])
    monkeypatch.setattr(worker, "evaluate", evaluate)
    worker.loop(stop)
    assert reached.is_set()


def test_activation_token_changes_on_pause(database):
    from alerts.trading.workflow_actions import record, signature

    with database.begin() as db:
        acct = seed(db, 2)
        row = db.query(m.Plan).filter_by(state="active").one()
        ctx = SimpleNamespace(session="browser")

        def signed():
            return signature(db, acct, ctx, row, "digest", 120)

        original = signed()
        record(db, row)
        assert signed() != original
        second = signed()
        row.state = "paused_entries"
        assert signed() != second


def test_worker_capability_fence(database):
    from alerts import runtime_health
    from alerts.storage import Preference
    from alerts.trading.workflow_actions import require_capability

    with database.begin() as db:
        require_capability(db)
        role = db.get(Preference, runtime_health.key("trading_management"))
        role.value = dict(role.value, watermark={})
        with pytest.raises(CapabilityError) as exc:
            require_capability(db)
        assert exc.value.code == "CLIENT_UPDATE_REQUIRED"


def test_exposure_requires_verified_snapshot():
    order = dict(
        symbol="EURUSD",
        ticket="a",
        open_price="1.10",
        sl="1.098",
        order_type="buy_limit",
        lots=".01",
    )
    acct = SimpleNamespace(
        identity={"currency": "USD"},
        snapshot={
            "orders": [order],
            "instruments": [dict(symbol="EURUSD", tick_size=".00001", tick_value="1")],
        },
    )
    assert workflow.risk_view(acct, 0, False, {}, [], [order])["reserved_usd"] is None
    assert workflow.risk_view(acct, 0, True, {}, [], [order])["reserved_usd"] in (
        "2",
        "2.0",
        "2.00",
    )
    order["sl"] = "0"
    assert workflow.risk_view(acct, 0, True, {}, [], [order])["reserved_usd"] is None


def test_five_second_stall_and_lost_wakeup(monkeypatch):
    """No input notifications. A stalled peer must not consume the scan budget."""
    from threading import Event
    from time import monotonic, sleep

    from alerts.publication_wakeup import PublicationWakeup
    from alerts.trading import worker

    stop = Event()
    slow_started = Event()
    samples = []

    def evaluate(ident, sample):
        if ident == "slow":
            slow_started.set()
            sleep(5)
            stop.set()
        else:
            slow_started.wait(1)
            samples.append(monotonic())

    monkeypatch.setattr(worker, "active_accounts", lambda: ["slow", "normal"])
    monkeypatch.setattr(worker, "evaluate", evaluate)
    monkeypatch.setattr(PublicationWakeup, "prepare", lambda self: None)
    start = monotonic()
    worker.loop(stop)
    assert len(samples) >= 3
    assert samples[0] - start < 2
    assert max(b - a for a, b in zip(samples, samples[1:])) < 2


def test_separate_protection_reference_levels():
    facts = {}
    owned = []
    steps = []
    for alias, side, stop in [("short", "sell", "1.075"), ("long", "buy", "1.06406")]:
        facts[alias] = dict(
            position_id=alias, anchor=dict(open_price="1.06953", sl=stop, order_type=side)
        )
        owned.append(SimpleNamespace(id=alias, remaining_lots="0.08"))
        steps.append(
            dict(
                id="protect_" + alias,
                module="protection",
                condition=dict(source="mt4_r_v1", threshold="1", kind="at_or_above"),
                intent=dict(position_step=alias, action="modify", sl_policy="entry_break_even_v1"),
            )
        )
    spec = dict(steps=steps)
    levels = workflow.upcoming(spec, facts, owned)
    assert [n["trigger_price"] for n in levels] == ["1.06406", "1.07500"]
    remaining = workflow.upcoming(spec, facts, owned, {"protect_short"})
    assert [n["step_id"] for n in remaining] == ["protect_long"]
    facts["short"]["anchor"]["risk_sl"] = None
    assert workflow.upcoming(spec, facts, owned)[0]["trigger_price"] is None


def test_fill_wins_against_reviewed_replacement(database, tmp_path):
    from alerts.storage import now_ms
    from alerts.trading import bridge, management, service, workflow_actions
    from alerts.trading import schemas as s
    from test_trading_entry_modes import pending_spec, prepare_deferred, start_deferred
    from test_trading_management import roundtrip
    from test_trading_revisions import quote

    from adapters.mt4.agent.mock import MockTerminal

    ctx = SimpleNamespace(session="local", agent_id="mobile-session", workflow=True)
    terminal = MockTerminal(tmp_path / "replacement.db", snapshot().model_dump())
    try:
        with database.begin() as db:
            acct = seed(db, 0)
            aid = acct.id
            acct.generation = acct.sequence = 1
            acct.observed_at = now_ms()
            body = pending_spec()
            draft = prepare_deferred(db, acct, body)
            start_deferred(db, acct, draft)
            pid = draft["id"]
            row = db.get(m.Plan, pid)
            body["steps"][0]["intent"]["price"] = "1.10210"
            new = service.save_plan(
                db,
                acct,
                s.SavePlan(
                    account_id=aid,
                    plan_id=pid,
                    expected_version=1,
                    idempotency_key="replacement",
                    spec=body,
                ),
            )
            token = workflow_actions.preview(db, acct, row, ctx)["activation"]
            request = s.ApproveAndStart(
                account_id=aid,
                plan_id=pid,
                version=2,
                digest=new["digest"],
                token=token["token"],
                expires=token["expires"],
                idempotency_key="new",
            )
            management.tick(db, acct)
        opening, _ = roundtrip(database, aid, terminal)
        with database.begin() as db:
            acct = service.account(db, aid)
            snap = terminal.snapshot()
            snap["orders"][0].update(status="position", order_type="sell")
            snap.update(sequence=acct.sequence + 1, captured_at=now_ms())
            bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
            quote(acct, "1.10200")
            management.tick(db, acct)
            with pytest.raises(CapabilityError):
                workflow_actions.start(db, acct, request, ctx)
            assert db.get(m.Plan, pid).approved_version == 1
            assert db.query(m.Position).one().origin_key == opening["command_id"]
            assert db.query(m.Command).count() == 1
            assert not bridge.dispatch(db, acct, 1)
    finally:
        terminal.close()


@pytest.mark.parametrize("continuous", [False, True])
def test_expired_holdings_renewal_rejects_old_page(database, monkeypatch, continuous):
    from alerts import storage
    from alerts.trading import management, service
    from alerts.trading import schemas as s
    from test_trading_handoff import external_order, external_spec, prepare

    with database.begin() as db:
        acct = seed(db, 0)
        acct.generation = acct.sequence = 1
        orders = [external_order("30"), external_order("31")]
        acct.snapshot = {**acct.snapshot, "orders": orders}
        acct.observed_at = acct.snapshot["captured_at"]
        body = external_spec(orders)
        body["expires_at"] = storage.now_ms() + 5000
        q = prepare(db, acct, body)
        first = service.apply_plan(db, acct, q)
        old = s.ControlPlan(
            account_id=acct.id,
            plan_id=q.plan_id,
            version=1,
            control="activate",
            idempotency_key="old",
        )
        at = body["expires_at"]
        monkeypatch.setattr(
            storage,
            "datetime",
            SimpleNamespace(now=lambda tz: SimpleNamespace(timestamp=lambda: (at + 0.1) / 1000)),
        )
        management.tick(db, acct)
        assert db.get(m.Plan, q.plan_id).state == "expired"
        expired = workflow.read(db, acct, only=q.plan_id)[0]["workflow"]
        assert (expired["group"], expired["phase"], expired["primary_action"]) == (
            "processing",
            "renewal",
            "renew",
        )
        body.pop("external")
        body["positions"] = {
            c["step_id"]: c["evidence"]["position_id"] for c in first["conditions"]
        }
        body["expires_at"] = at + 3600000
        if continuous:
            body.update(management_end="until_flat", expires_at=None)
        renewal = prepare(db, acct, body, pid=q.plan_id, version=1)
        active = service.apply_plan(db, acct, renewal)
        assert active["state"] == "active" and active["approved_version"] == 2
        with pytest.raises(CapabilityError):
            service.control_plan(db, acct, old)
        assert active["workflow"]["positions"] == 2
        if continuous:
            assert active["approved_spec"]["expires_at"] is None
            assert active["approved_spec"]["management_end"] == "until_flat"
            at += 90 * 86400000
            acct.observed_at = at
            acct.snapshot = {**acct.snapshot, "captured_at": at}
            management.tick(db, acct)
            assert db.get(m.Plan, q.plan_id).state == "active"
        assert db.query(m.Assignment).filter_by(ended_at=None).count() == 2
        assert db.query(m.Command).count() == 0


def test_offline_short_window_and_transport_recovery(database, monkeypatch):
    import httpx
    from alerts import notify, storage
    from alerts.trading import service, workflow_issues

    at = 1794920400000
    monkeypatch.setattr(notify.settings, "ntfy_topic", "fixture-never-network")
    monkeypatch.setattr(notify.settings, "delivery_enabled", True)
    monkeypatch.setattr(notify, "now_ms", lambda: at)
    monkeypatch.setattr(storage, "now_ms", lambda: at)
    with database.begin() as db:
        acct = seed(db, 2)
        aid = acct.id
        pid = db.query(m.Plan).filter_by(state="active").one().id
        rev = db.get(m.Revision, (pid, 1))
        rev.spec = dict(rev.spec, notify_ntfy=True, entry_deadline=at + 30000)
        cmd = m.Command(
            account_id=aid,
            plan_id=pid,
            version=1,
            request_id="lost",
            step_id="entry",
            intent_hash="a" * 64,
            state="unknown",
            payload={"action": "open"},
            expires_at=at + 60000,
            updated_at=at - 61000,
        )
        db.add(cmd)
        db.flush()
        service.event(db, acct, "command_unknown", {}, plan_id=pid, command_id=cmd.id)
        workflow_issues.scan(db, acct, at)
        db.flush()
        assert db.query(storage.Notification).count() == 3
        db.query(storage.Outbox).update({"next_at": at})
    sent = []
    with httpx.Client(
        transport=httpx.MockTransport(lambda req: (sent.append(req), httpx.Response(503))[1])
    ) as client:
        notify.deliver_once(client)
        assert len(sent) == 1
        with database.begin() as db:
            acct = db.get(m.Account, aid)
            acct.observed_at = at
            acct.snapshot = dict(acct.snapshot, captured_at=at)
            db.query(m.Command).one().state = "rejected"
            db.flush()
            workflow_issues.scan(db, acct, at + 1)
        at += 360000
        notify.deliver_once(client)
        assert len(sent) == 1
    with database.begin() as db:
        assert db.query(storage.Outbox).filter_by(status="cancelled").count() == 3
        notes = db.query(storage.Notification).all()
        assert sum(bool(n.payload.get("resolved_at")) for n in notes) == 3
        assert all(n.ack_at is None for n in notes)
        assert [n.payload["title"] for n in notes if not n.payload.get("resolved_at")] == ["计划需要处理"]


def test_notification_monitor_detects_all_trading_roles_stopped(database, monkeypatch):
    from alerts import notification_runtime, runtime_health, storage

    roles = runtime_health.TRADING_ROLES
    monkeypatch.setattr(
        runtime_health, "expected_roles", lambda: tuple("trading:" + r for r in roles)
    )
    with database.begin() as db:
        for role in roles:
            row = db.get(storage.Preference, runtime_health.key(role))
            row.value = dict(row.value, checked_at=storage.now_ms() - 60000)
    for _ in range(2):
        notification_runtime.inspect_health()
    with database.begin() as db:
        notice = db.query(storage.Notification).one()
        assert all(role in notice.payload["message"] for role in roles)
        for role in roles:
            row = db.get(storage.Preference, runtime_health.key(role))
            row.value = dict(row.value, checked_at=storage.now_ms())
    for _ in range(2):
        notification_runtime.inspect_health()
    with database.begin() as db:
        assert db.query(storage.Notification).count() == 2
        assert sum("已恢复" in n.payload["message"] for n in db.query(storage.Notification)) == 1


def test_decision_gates_and_mcp_read_only(database):
    with database.begin() as db:
        acct = seed(db, 1)
        p = db.query(m.Plan).filter_by(state="draft").one()
        p.state, p.approved_version = "approved", 1
        acct.enabled = False
        db.flush()
        data = workflow.page(db, acct)
        w = data["plans"][0]["workflow"]
        actions = {a["action"]: a for a in w["actions"]}
        assert not actions["activate"]["available"]
        assert actions["activate"]["resolution"] == "view_account"
        assert actions["pause_risk"]["available"]
        assert workflow.mcp_view(data)["plans"][0]["workflow"]["actions"] == []
        assert w["controls_enabled"] and w["primary_action"] == "activate" and w["actions"]
        acct.enabled = True
        w = workflow.read(db, acct)[0]["workflow"]
        assert w["actions"][0]["available"]


def test_account_disable_invalidates_reviews_without_enrolling_legacy(database):
    from alerts.trading import service, workflow_actions

    with database.begin() as db:
        acct = seed(db, 5)
        acct.enabled = True
        tracked, legacy = db.query(m.Plan).filter_by(state="active").all()
        gate = workflow_actions.record(db, tracked)
        seq = gate.sequence
        service.set_execution(db, acct, SimpleNamespace(enabled=False, environment="demo"))
        assert tracked.state == legacy.state == "stopped"
        assert gate.sequence == seq + 1
        assert not db.get(m.PlanControl, legacy.id)


@pytest.mark.parametrize("minimum", [WORKFLOW_FORMAT + 1, 0, None, True, "1"])
def test_incompatible_worker_cannot_claim_role(database, monkeypatch, minimum):
    from alerts import runtime_health
    from alerts.storage import Preference
    from alerts.trading import worker, workflow_actions

    key = workflow_actions.MINIMUM_FORMAT_KEY
    with database.begin() as db:
        from sqlalchemy.orm.attributes import flag_modified

        marker = db.merge(Preference(key=key, value={"minimum": minimum}))
        # JSON true compares equal to 1 in Python. Force the malformed test row to disk.
        flag_modified(marker, "value")
        owner = db.get(Preference, runtime_health.key("trading_management")).value
    from alerts.storage import bootstrap

    monkeypatch.setattr(worker, "bootstrap", lambda: bootstrap(database.kw["bind"]))
    monkeypatch.setattr(
        worker, "run_group", lambda *_a, **_kw: pytest.fail("incompatible worker started")
    )
    with pytest.raises(RuntimeError, match="Unsupported OMS"):
        worker.run()
    with database.begin() as db:
        assert db.get(Preference, runtime_health.key("trading_management")).value == owner
        assert db.get(Preference, key).value["minimum"] == minimum


def test_existing_control_upgrade_only_initializes_floor_once(database):
    from alerts.storage import Preference, bootstrap
    from alerts.trading import workflow_actions as actions

    key = actions.MINIMUM_FORMAT_KEY
    with database.begin() as db:
        seed(db, 2)
        actions.record(db, db.query(m.Plan).filter_by(state="active").one())
        db.delete(db.get(Preference, key))
        db.delete(db.get(Preference, "oms.workflow_format_initialized"))
    bootstrap(database.kw["bind"])
    with database.begin() as db:
        actions.check_execution_format(db)
        assert db.query(m.PlanControl).count() == 1
        db.delete(db.get(Preference, key))
    bootstrap(database.kw["bind"])
    with database.begin() as db, pytest.raises(RuntimeError, match="marker is missing"):
        actions.check_execution_format(db)


def test_coordination_never_promotes_a_single_ticket_to_group_flat():
    from alerts.trading.coordination import priority

    orders = {"t": {"lots": "0.01", "sl": "1.00", "order_type": "buy"}}
    def rank(action, proof=None, **values):
        cmd = SimpleNamespace(id="cmd", step_id="s", updated_at=0,
                              payload=dict(action=action, ticket="t", **values))
        return priority(cmd, orders, {"coordination":proof or {}})
    assert rank("cancel") < rank("close", {"flatten":True}) < rank("modify", sl="1.04")
    assert rank("modify", sl="1.04") < rank("modify", sl="1.02") < rank("close", lots="0.01")
    assert rank("close", lots="0.01") < rank("modify", tp="1.05") < rank("open", {"add":True}) < rank("open")


def test_floor_raised_only_by_ready_v2_worker(database):
    from alerts import runtime_health
    from alerts.storage import Preference
    from alerts.trading import workflow_actions as actions

    with database.begin() as db:
        role = db.get(Preference, runtime_health.key("trading_management"))
        marker = db.get(Preference, actions.MINIMUM_FORMAT_KEY)
        marker.value = {"minimum":1}
        role.value = dict(role.value, watermark={"workflow":1})
        db.flush()
        with pytest.raises(CapabilityError):
            actions.require_v2(db)
        assert marker.value["minimum"] == 1
        role.value = dict(role.value, watermark={"workflow":2})
        actions.require_v2(db)
        assert marker.value["minimum"] == 2


@pytest.mark.parametrize("state", ["expired", "transferred", "released", "completed", "unexpected"])
def test_only_verified_closure_can_end(state):
    plan = SimpleNamespace(state=state, version=1, approved_version=1)
    assert workflow.classify(plan, {}, [], [], [], False, False)[0] == "processing"
    if state != "completed":
        return
    for states, facts, positions, pending in [
        (["rejected"], [], [], False), (["expired"], [], [], False),
        (["unknown"], [], [], False), (["accepted"], [], [], False),
        ([], [{"exit_interrupted": True}], [], False),
        ([], [{"status": "needs_review"}], [], False),
        ([], [{"quality_review": True}], [], False),
        ([], [], [1], False), ([], [], [], True),
    ]:
        assert workflow.classify(plan, {}, states, facts, positions, pending, False, verified=True)[0] == "processing"
    assert workflow.classify(plan, {}, [], [{"status": "observing"}], [], False, False, verified=True)[0] == "ended"


@pytest.mark.parametrize("reason", ["BRIDGE_OFFLINE", "EA_ONLINE", "BROKER_ONLINE", "mt4_continuation",
                                     "trading_management", "SNAPSHOT_STALE", "CHECK_PENDING", "SNAPSHOT_ERRORS",
                                     "COMPLETE", "QUOTE_STALE", "FX_QUOTE_STALE", "ANALYSIS_INPUT_PENDING",
                                     "EXECUTION_NOT_READY"])
def test_watch_recovers_after_fresh_check(database, monkeypatch, reason):
    from alerts.storage import now_ms
    from alerts.trading import supervision, workflow_issues

    with database.begin() as db:
        acct = seed(db, 2)
        plan = db.query(m.Plan).filter_by(state="active").one()
        at = now_ms()
        def scan():
            db.flush()
            workflow_issues.scan(db, acct, at)
            db.flush()
            return workflow.read(db, acct, plan.id, sample=at)[0]["workflow"]

        monkeypatch.setattr(supervision, "unavailable", lambda *_: reason)
        assert scan()["phase"] == "unstable"
        monkeypatch.setattr(supervision, "now_ms", lambda: at)
        at += 100
        supervision.record(db, plan)
        monkeypatch.setattr(supervision, "unavailable", lambda *_: None)
        assert scan()["phase"] == "recovering"
        at += 100
        supervision.record(db, plan, reason="MARKET_CLOSED")
        waiting = scan()
        assert waiting["phase"] == ("observing" if reason == "QUOTE_STALE" else "recovering")
        assert waiting["watch_gap"]["reason"] == reason
        at += 100
        supervision.record(db, plan)
        assert scan()["group"] == "watching"
        assert scan()["watch_gap"] is None
        assert db.query(m.Command).count() == 0
        assert any(e.payload.get("gap", {}).get("reason") == reason for e in
                   db.query(m.Event).filter_by(kind="workflow_recovered", plan_id=plan.id))


def test_non_connection_interruption_survives_reconnect_until_review(database):
    from alerts.storage import Notification, now_ms
    from alerts.trading import schemas, workflow_actions, workflow_issues

    with database.begin() as db:
        acct = seed(db, 2)
        plan = db.query(m.Plan).filter_by(state="active").one()
        at = now_ms()

        def view():
            db.flush()
            return workflow.read(db, acct, plan.id)[0]["workflow"]

        def scan():
            workflow_issues.scan(db, acct, now_ms())
            return view()

        assert view()["group"] == "watching"
        rev = db.get(m.Revision, (plan.id, 1))
        rev.approved_at = at - 60000
        assert view()["reason_code"] == "CHECK_PENDING"
        rev.approved_at = at
        acct.enabled = False
        assert scan()["phase"] == "interrupted"
        acct.enabled = True
        recovered = scan()
        assert recovered["phase"] == "gap_review"
        assert scan()["group"] == "processing"
        assert db.query(Notification).count() == 2  # disabled, then review required
        q = schemas.WorkflowControl(account_id=acct.id, plan_id=plan.id, control="review_gap",
            gap_id=recovered["watch_gap"]["id"], idempotency_key="review", control_seq=0,
            approved_version=1, version=1)
        acct.enabled = False
        scan()
        acct.enabled = True
        again = scan()
        with pytest.raises(CapabilityError):
            workflow_actions.change(db, acct, q)
        workflow_actions.change(db, acct, q.model_copy(update={"gap_id": again["watch_gap"]["id"]}))
        assert scan()["group"] == "watching"
        assert db.query(m.Command).count() == 0
        assert plan.state == "active"


def test_expiry_history_is_bounded_and_disabled_account_skips_replay(database, monkeypatch):
    from alerts.trading import workflow_issues

    with database.begin() as db:
        acct = seed(db, 2)
        plan = db.query(m.Plan).filter_by(state="active").one()
        plan.state = "expired"
        for i in range(100):
            db.add(m.Event(account_id=acct.id, plan_id=plan.id, source_key=f"expiry:{i}",
                           observed_at=i + 1, kind="plan_expired",
                           payload={"reason": "entry_deadline" if i == 99 else "user_cancelled"}))
        db.flush()
        seen = []
        original = workflow.outcome_code

        def count(kind, payload):
            seen.append(kind)
            return original(kind, payload)

        monkeypatch.setattr(workflow, "outcome_code", count)
        w = workflow.read(db, acct, plan.id)[0]["workflow"]
        assert seen == ["plan_expired"]
        assert (w["group"], w["outcome_code"]) == ("processing", "unfilled")
        acct.enabled = False
        workflow_issues.scan(db, acct, acct.observed_at)
        assert seen == ["plan_expired"]


@pytest.mark.parametrize("outage_ms", [1000, 30000, 130000, 180000, 400000])
def test_broker_reconnect_does_not_create_review(database, monkeypatch, outage_ms):
    from alerts.storage import Notification, now_ms
    from alerts.trading import supervision, workflow_issues

    with database.begin() as db:
        acct = seed(db, 2)
        plan = db.query(m.Plan).filter_by(state="active").one()
        at = now_ms()
        rev = db.get(m.Revision, (plan.id, 1))
        rev.spec = dict(rev.spec, expires_at=at + 300000)
        monkeypatch.setattr(supervision, "now_ms", lambda: at)

        def scan(online):
            acct.observed_at = at
            acct.snapshot = dict(acct.snapshot, broker_online=online, captured_at=at)
            db.flush()
            workflow_issues.scan(db, acct, at)
            db.flush()
            return workflow.read(db, acct, plan.id, sample=at)[0]["workflow"]

        assert scan(False)["phase"] == "unstable"
        at += outage_ms
        result = scan(False)
        if outage_ms < 300000:
            assert result["phase"] == ("unstable" if outage_ms < 30000 else
                                       "recovering" if outage_ms < 180000 else "reconnecting")
            assert result["group"] == "watching"
        at += 10
        supervision.record(db, plan)
        if outage_ms >= 300000:
            assert scan(True)["reason_code"] == "MANAGEMENT_DUE"
            assert scan(True)["group"] == "processing"
            return
        assert scan(True)["phase"] == ("reconnecting" if outage_ms >= 180000 else "recovering")
        at += 6000
        supervision.record(db, plan)
        result = scan(True)
        assert result["group"] == "watching", (result["phase"], result["reason_code"], result["watch_gap"])
        assert scan(True)["watch_gap"] is None
        assert db.query(Notification).count() == int(outage_ms >= 180000)
        assert db.query(m.Event).filter_by(kind="workflow_recovered", plan_id=plan.id).count() == 1
        assert db.query(m.Command).count() == 0


def test_verified_retry_only_resolves_linked_failures():
    def cmd(key, state, verified=False, version=1):
        return SimpleNamespace(id=key, version=version, state=state, payload={"action": "open"},
                               result={"broker_verified": verified})

    failures = [cmd("a", "expired"), cmd("b", "rejected"), cmd("other", "expired")]
    links = {"c": "b", "b": "a"}
    for last in (cmd("c", "unknown"), cmd("c", "succeeded"), cmd("c", "succeeded", True, 2)):
        assert not workflow.resolved_failures([*failures, last], links)
    assert workflow.resolved_failures([*failures, cmd("c", "succeeded", True)], links) == {"a", "b"}


def test_guard_wait_and_transfer_do_not_hide_risk():
    plan = SimpleNamespace(state="active", approved_version=1, version=2)
    for code, expected in [("DEPENDENCY_PENDING", "watching"), ("POSITION_CHANGED", "processing")]:
        assert workflow.classify(plan, {}, [], [{"guard_waiting": code}], [], False, False)[0] == expected
    plan.state = "transferred"
    for commands, positions, pending in [(["unknown"], [], False), ([], [1], False), ([], [], True)]:
        assert workflow.classify(plan, {}, commands, [], positions, pending, False, settled=True)[0] == "processing"


def test_flapping_before_evaluation_keeps_original_outage(database):
    from alerts.storage import Notification, now_ms
    from alerts.trading import workflow_issues

    with database.begin() as db:
        acct = seed(db, 2)
        plan = db.query(m.Plan).filter_by(state="active").one()
        rev = db.get(m.Revision, (plan.id, 1))
        rev.spec = dict(rev.spec, expires_at=None)
        start = now_ms()

        def scan(offset, online):
            at = start + offset
            acct.observed_at = at
            acct.snapshot = dict(acct.snapshot, captured_at=at, broker_online=online)
            from alerts.storage import Preference
            from alerts.trading.supervision import key
            db.merge(Preference(key=key(plan), value=dict(last_checked_at=at, reason="MARKET_CLOSED")))
            db.flush()
            workflow_issues.scan(db, acct, at)
            db.flush()
            return workflow.read(db, acct, plan.id, sample=at)[0]["workflow"]

        assert scan(0, False)["phase"] == "unstable"
        assert scan(170000, True)["phase"] == "recovering"
        assert scan(180000, False)["phase"] == "reconnecting"
        assert scan(190000, True)["group"] == "watching"
        assert scan(200000, False)["watch_gap"]["since"] == start
        assert db.query(Notification).count() == 1
        assert db.query(m.Command).count() == 0


def test_old_snapshot_and_missing_inspector_keep_reconnecting(database):
    from alerts.storage import now_ms

    with database.begin() as db:
        acct = seed(db, 2)
        at = now_ms()
        plan = db.query(m.Plan).filter_by(state="active").one()
        acct.observed_at = at - 300000
        assert workflow.read(db, acct, plan.id, sample=at)[0]["workflow"]["phase"] == "reconnecting"
        acct.observed_at = at
        acct.snapshot = dict(acct.snapshot, broker_online=False)
        assert workflow.read(db, acct, plan.id)[0]["workflow"]["phase"] == "reconnecting"


def test_system_pause_with_position_requires_attention():
    plan = SimpleNamespace(state="paused_entries", approved_version=1, version=1)
    spec = {"steps": [{"module": "exit"}]}
    assert workflow.classify(plan, spec, [], [], [1], False, False)[0] == "processing"
    assert workflow.classify(plan, spec, [], [], [1], False, False, manual_pause=True)[0] == "watching"


def test_quote_alert_and_later_bridge_gap_survive_session_change(database, monkeypatch):
    from alerts.storage import Notification, now_ms
    from alerts.trading import supervision, workflow_issues

    with database.begin() as db:
        acct = seed(db, 2)
        plan = db.query(m.Plan).filter_by(state="active").one()
        rev = db.get(m.Revision, (plan.id, 1))
        rev.spec = dict(rev.spec, expires_at=None)
        at = now_ms()
        monkeypatch.setattr(supervision, "now_ms", lambda: at)

        def scan(reason, online=True):
            acct.observed_at = at
            acct.snapshot = dict(acct.snapshot, captured_at=at, broker_online=online)
            supervision.record(db, plan, reason=reason)
            db.flush()
            workflow_issues.scan(db, acct, at)
            db.flush()
            return workflow.read(db, acct, plan.id, sample=at)[0]["workflow"]

        gap = scan("QUOTE_STALE")["watch_gap"]
        at += 180001
        assert scan("QUOTE_STALE")["group"] == "watching"
        assert db.query(Notification).one().payload["title"] == "值守等待行情更新"
        assert scan("MARKET_CLOSED", False)["watch_gap"]["reason"] == "BROKER_ONLINE"
        result = scan("MARKET_CLOSED")
        assert result["phase"] == "reconnecting"
        assert result["watch_gap"]["since"] == gap["since"]
        assert db.query(m.Command).count() == 0
