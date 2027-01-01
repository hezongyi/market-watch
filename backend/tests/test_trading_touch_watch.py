"""GTC supervision and notification tests; never publish to a real broker or phone."""

import pytest
from alerts import storage
from alerts.trading import models as m
from alerts.trading import position_watch, supervision, workflow, workflow_issues
from test_trading_handoff import external_order
from test_trading_postgres import pg as pg
from test_trading_workflow import seed


@pytest.fixture
def watch(database, monkeypatch):
    with database.begin() as db:
        acct = seed(db, 0)
        t = storage.now_ms()
        progress = {}
        read_progress = workflow.touch_progress
        monkeypatch.setattr(workflow, "touch_progress", lambda db, acct, p: progress.get(p.id) or read_progress(db, acct, p))
        monkeypatch.setattr(supervision, "unavailable", lambda *_: None)

        def add(symbol="EURUSD"):
            plan = m.Plan(account_id=acct.id, state="active", version=1, approved_version=1)
            db.add(plan)
            db.flush()
            spec = dict(title="touch", schema_version=2, expires_at=None, management_end="until_flat",
                        entry_policy=dict(mode="touch_v1", parts=3), notify_ntfy=True,
                        steps=[dict(id="first", module="entry", condition=dict(kind="immediate"),
                                    intent=dict(action="open", symbol=symbol, order_type="sell_limit",
                                                price="1.1", sl="1.10300"))])
            db.add(m.Revision(plan_id=plan.id, version=1, account_id=acct.id, spec=spec,
                              approved_at=t, digest="d" * 64))
            db.flush()
            return plan

        def scan(at, online=True):
            acct.snapshot = dict(acct.snapshot, captured_at=at, ea_online=online, broker_online=online)
            acct.observed_at = at
            db.flush()
            workflow_issues.scan(db, acct, at)
            db.flush()
            return {r["id"]: r["workflow"] for r in workflow.read(db, acct, sample=at)}

        yield db, acct, t, add, scan, progress


def test_gtc_connection_group_reminders_and_recovery(watch, monkeypatch):
    db, acct, t, add, scan, progress = watch
    monkeypatch.setattr(storage.settings, "ntfy_topic", "fixture-no-transport")
    monkeypatch.setattr(storage.settings, "delivery_enabled", True)
    plans = [add(), add()]
    for p in plans:
        progress[p.id] = dict(parts=1, triggered=False, last_confirmed_at=t, orders=[
            dict(lots="0.01", price="1.10000", sl="1.10300", ticket=p.id, status="pending")])
    acct.snapshot["orders"] = [dict(external_order(p.id), status="pending", order_type="sell_limit",
                                    lots="0.01", gtc=True) for p in plans]
    for delta, phase, expected in [(0, "unstable", 0), (29000, "unstable", 0),
                                   (30000, "recovering", 0), (179999, "recovering", 0),
                                   (180000, "reconnecting", 1), (1979999, "reconnecting", 1),
                                   (1980000, "reconnecting", 2), (31*86400000, "reconnecting", 3)]:
        views = scan(t+delta, False)
        assert all((w["group"], w["phase"]) == ("watching", phase) for w in views.values())
        assert db.query(storage.Notification).count() == expected
    notice = db.query(storage.Notification).first()
    assert all(p.id[:8] in notice.payload["message"] for p in plans)
    assert "1.10000" in notice.payload["message"] and "1.10300" in notice.payload["message"]
    later = t + 31*86400000 + 1000
    monkeypatch.setattr(supervision, "now_ms", lambda: later)
    for p in plans:
        supervision.record(db, p, reason="PENDING_ENTRY")
    assert all(w["phase"] == "reconnecting" for w in scan(later).values())
    assert db.query(storage.Notification).count() == 3
    later += 6000
    for p in plans:
        supervision.record(db, p, reason="PENDING_ENTRY")
    for _ in range(2):
        assert all(w["phase"] == "pending" and not w["watch_gap"] for w in scan(later).values())
    assert db.query(storage.Notification).count() == 4
    assert db.query(storage.Outbox).count() == 4
    assert db.query(m.Command).count() == 0


def test_boundaries_ignore_healthy_wait_and_closed_market(watch, monkeypatch):
    db, acct, t, add, scan, _ = watch
    p = add()
    now = t+40*86400000
    monkeypatch.setattr(supervision, "now_ms", lambda: now)
    supervision.record(db, p, reason="MARKET_CLOSED")
    assert scan(now)[p.id]["phase"] == "observing"
    assert not db.query(storage.Notification).count()
    spec = db.get(m.Revision, (p.id, 1)).spec
    assert "有效目标" in position_watch.next_action(p, spec, {}, [], [])["next"]
    source = dict(timeframe="M1", calendar="utc")
    step = dict(spec["steps"][0], condition=dict(signal=source))
    facts = {"first": dict(touch=dict(evaluated_at=t))}
    result = workflow.touch_update(dict(steps=[step]), facts, None, t, now)
    assert result["overdue_since"] == (t//60000+1)*60000
    assert result["latest_due_at"] == now//60000*60000
    facts["first"]["touch"]["triggered"] = True
    assert "overdue_since" not in workflow.touch_update(dict(steps=[step]), facts, None, t, now)


def test_touch_partial_fixed_stop_unknown_remainder_and_late_fill(watch):
    db, acct, t, add, scan, progress = watch
    p = add()
    group = m.TradingGroup(account_id=acct.id, symbol="EURUSD", direction="sell")
    db.add(group)
    db.flush()
    live = [dict(external_order(str(i)), lots="0.03", status="pending", order_type="sell_limit",
                 gtc=True, comment="MW:part"+str(i)) for i in range(3)]
    acct.snapshot["orders"] = live
    parts = [dict(cmd="part"+str(i), lots="0.03") for i in range(3)]
    db.add(m.ConditionState(plan_id=p.id, version=1, step_id="first",
                            evidence=dict(touch=dict(parts=parts, triggered=True))))
    for i, order in enumerate(live):
        db.add(m.Command(account_id=acct.id, plan_id=p.id, version=1, id="part"+str(i),
                         request_id=str(i), step_id="leg"+str(i), intent_hash="a"*64, state="succeeded",
                         payload=dict(action="open", sl="1.10300", lots="0.03", gtc=True),
                         expires_at=t+10000, result=dict(broker_verified=True, order=dict(order))))
    db.flush()

    def fill(i):
        order = next(o for o in live if o["ticket"] == str(i))
        order.update(status="position", order_type="sell")
        pos = m.Position(account_id=acct.id, group_id=group.id, source_plan_id=p.id, origin_key="part"+str(i),
                         ticket=str(i), anchor=dict(order), remaining_lots="0.03", status="open")
        db.add(pos)
        db.flush()
        db.add(m.Assignment(account_id=acct.id, position_id=pos.id, generation=1, plan_id=p.id, version=1))
        db.flush()
        return pos

    pos = fill(0)
    for _ in range(2):
        w = scan(t)[p.id]
        assert (w["phase"], w["positions"], w["pending"], w["managing"]) == ("fixed_stop", 1, 2, False)
    note = db.query(storage.Notification).one()
    assert "1/3" in note.payload["message"] and "0.06 手仍挂" in note.payload["message"]
    db.get(m.Command, "part2").state = "unknown"
    assert scan(t+1, False)[p.id]["phase"] == "unknown"
    db.get(m.Command, "part2").state = "succeeded"
    live[1]["sl"] = "0"
    assert scan(t+2)[p.id]["group"] == "processing"
    live[1]["sl"] = "1.10300"
    live.pop(0)
    pos.status, pos.remaining_lots = "closed", "0"
    db.query(m.Assignment).filter_by(position_id=pos.id).one().ended_at = t+3
    assert scan(t+3)[p.id]["group"] == "watching"
    assert any(n.payload["title"] == "持仓已平，仍有挂单" for n in db.query(storage.Notification))
    fill(1)
    assert scan(t+4)[p.id]["positions"] == 1
    assert any("余单已成交" in n.payload["title"] for n in db.query(storage.Notification))
    p.state = "completed"
    assert scan(t+5)[p.id]["group"] == "processing"


def test_touch_risk_not_masked_by_outage(watch):
    db, acct, t, add, scan, progress = watch
    plan = add()
    progress[plan.id] = dict(parts=1, triggered=False, orders=[dict(status="unknown", lots="0.03")])
    assert scan(t, False)[plan.id]["phase"] == "unknown"
    assert scan(t+180000, False)[plan.id]["group"] == "processing"
    assert any(n.payload["title"] == "计划需要处理" for n in db.query(storage.Notification))


@pytest.mark.parametrize("cause", ["trading_management", "mt4_continuation"])
def test_unavailable_worker_keeps_touch_watching_without_hiding_a_real_issue(watch, monkeypatch, cause):
    db, acct, t, add, scan, progress = watch
    p = add()
    monkeypatch.setattr(supervision, "unavailable", lambda *_: cause)
    assert scan(t)[p.id]["phase"] == "unstable"
    assert scan(t+180000)[p.id]["phase"] == "reconnecting"
    assert db.query(storage.Notification).count() == 1
    db.add(m.ConditionState(plan_id=p.id, version=1, step_id="first", evidence={"status": "needs_review"}))
    assert scan(t+180010)[p.id]["phase"] == "reconcile"
    assert db.query(storage.Notification).count() == 2


def test_touch_watch_survives_inspector_restart_postgres(pg, monkeypatch):
    from conftest import trading_heartbeats

    engine, factory = pg
    storage.Base.metadata.create_all(engine)
    trading_heartbeats(factory)
    monkeypatch.setattr(workflow, "touch_progress", lambda *_: None)
    monkeypatch.setattr(supervision, "unavailable", lambda *_: None)
    with factory.begin() as db:
        acct = seed(db, 2)
        aid = acct.id
        plan = db.query(m.Plan).filter_by(state="active").one()
        pid = plan.id
        t = storage.now_ms()
        rev = db.get(m.Revision, (pid, 1))
        rev.spec = dict(rev.spec, entry_policy=dict(mode="touch_v1", parts=3), management_end="until_flat",
                        expires_at=None, steps=[dict(id="first", module="entry", condition=dict(kind="immediate"),
                                                   intent=dict(action="open", symbol="EURUSD",
                                                               order_type="sell_limit", price="1.1"))])
        acct.snapshot = dict(acct.snapshot, ea_online=False)
        db.flush()
        workflow_issues.scan(db, acct, t)
    for delta in (179999, 180000, 180001):
        with factory.begin() as db:
            acct = db.get(m.Account, aid)
            workflow_issues.scan(db, acct, t+delta)
            db.flush()
            w = workflow.read(db, acct, pid, sample=t+delta)[0]["workflow"]
            assert w["watch_gap"]["since"] == t
            assert w["group"] == "watching"
            assert db.query(storage.Notification).count() == int(delta >= 180000)


@pytest.mark.parametrize("rolling", [False, True])
def test_weekend_gap_pause_restart_and_verified_recovery(watch, monkeypatch, rolling):
    db, acct, start, add, scan, _ = watch
    monkeypatch.setattr(storage.settings, "ntfy_topic", "fixture-no-transport")
    monkeypatch.setattr(storage.settings, "delivery_enabled", True)
    p = add()
    pid = p.id
    if not rolling:
        rev = db.get(m.Revision, (pid, 1))
        rev.spec = {k: v for k, v in rev.spec.items() if k != "entry_policy"}
    at = start
    monkeypatch.setattr(supervision, "now_ms", lambda: at)

    def inspect(offset, reason):
        nonlocal at
        at = start + offset
        supervision.record(db, p, reason=reason)
        db.flush()
        db.expire_all()
        view = scan(at)[pid]
        assert view["group"] == "watching" and view["running"]
        return view

    gap = inspect(0, "QUOTE_STALE")["watch_gap"]
    for offset, count in [(179999, 0), (180000, 1), (1979999, 1), (1980000, 2)]:
        inspect(offset, "QUOTE_STALE")
        assert db.query(storage.Notification).count() == count
    # Simulate an upgrade while an existing alert is active.
    pending = db.get(storage.Preference, "oms.issues." + acct.id)
    saved = db.get(storage.Preference, "oms.watch_gaps." + acct.id)
    saved.value = {pid: gap}
    omit = "gap_ids" if rolling else "sent_at"
    pending.value = {k: {name: value for name, value in v.items() if name != omit}
                     for k, v in pending.value.items()}
    weekend = 3 * 86400000
    for delta in (2000000, weekend):
        assert inspect(delta, "MARKET_CLOSED")["watch_gap"]["id"] == gap["id"]
        assert db.query(m.Event).filter_by(kind="workflow_recovered").count() == 0
        assert not db.query(storage.Outbox).filter_by(status="pending").count()
    assert inspect(weekend + 1, None)["watch_gap"]["recovered_at"]
    assert inspect(weekend + 2, "QUOTE_STALE")["watch_gap"]["id"] == gap["id"]
    assert db.query(storage.Notification).count() == 2
    assert inspect(weekend + 5000, None)["watch_gap"]
    assert db.query(m.Event).filter_by(kind="workflow_recovered").count() == 0
    for offset in (10000, 15000):
        assert not inspect(weekend + offset, None)["watch_gap"]
    assert db.query(storage.Notification).count() == 3
    assert db.query(storage.Outbox).filter_by(status="pending").count() == 1
    assert db.query(m.Event).filter_by(kind="workflow_recovered", plan_id=pid).count() == 1
    assert db.query(m.Command).count() == 0


def test_staggered_quote_outages_do_not_share_unearned_recovery(watch, monkeypatch):
    db, acct, t, add, scan, _ = watch
    a, b = add(), add("USDCAD")
    at = t
    monkeypatch.setattr(supervision, "now_ms", lambda: at)

    def check(offset, first, second):
        nonlocal at
        at = t + offset
        for plan, stale in ((a, first), (b, second)):
            supervision.record(db, plan, reason="QUOTE_STALE" if stale else None)
        scan(at)
        return db.query(storage.Notification).count()

    assert check(0, True, False) == 0
    assert check(180000, True, False) == 1
    assert check(181000, True, True) == 1
    assert check(185000, True, False) == 1
    assert check(190000, True, False) == 1
    assert check(195000, False, True) == 1
    assert check(200000, False, True) == 2
    assert check(374999, False, True) == 2
    assert check(375000, False, True) == 3
    assert db.query(m.Command).count() == 0
