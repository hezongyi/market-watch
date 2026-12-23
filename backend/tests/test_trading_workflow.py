from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import models as m
from alerts.trading import workflow
from sqlalchemy import event
from test_trading_commands import snapshot
from test_trading_mcp import trading_client as trading_client


def seed(db, count):
    snap = snapshot().model_dump(mode="json")
    acct = m.Account(identity=snap["identity"], snapshot=snap, token_hash="sample", enabled=True)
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

    draft = post(
        "plans",
        dict(account_id=aid, expected_version=0, spec=pending_spec(), idempotency_key="new"),
    ).json()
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

        for seconds, n in [(0, 0), (59, 0), (60, 1), (119, 1), (120, 2), (130, 2)]:
            scan(db, acct, at + seconds * 1000)
            assert len(notices()) == n
        cmd.state = "rejected"
        db.flush()
        scan(db, acct, at + 140000)
        assert all(note.payload["resolved_at"] == at + 140000 for note in notices())
        cmd.state = "unknown"
        cmd.updated_at = at + 150000
        db.flush()
        scan(db, acct, at + 210000)
        assert len(notices()) == 3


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
    facts["short"]["anchor"]["risk_sl"] = None
    assert workflow.upcoming(spec, facts, owned)[0]["trigger_price"] is None
