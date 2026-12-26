import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from alerts.trading import models as m
from alerts.trading.order_links import record_event
from alerts.trading.plan_history import history
from alerts.trading.schemas import PlanHistoryQuery
from sqlalchemy import select
from test_trading_archive import setup_db


def plan(db, account, ident):
    row = m.Plan(id=ident, account_id=account.id, version=1, approved_version=1, state="active")
    db.add(row)
    db.add(m.Revision(plan_id=ident, version=1, account_id=account.id,
                      spec={"title": ident, "steps": []}, digest="a" * 64))
    db.flush()
    return row


def command(db, account, plan_id, ident, payload, result=None):
    row = m.Command(id=ident, account_id=account.id, request_id=ident, plan_id=plan_id,
                    version=1, step_id="entry", intent_hash="b" * 64,
                    payload=payload, state="succeeded", generation=1, expires_at=1,
                    result=result)
    db.add(row)
    db.flush()
    return row


def test_open_receipt_creates_explicit_trade_reference_and_keeps_partial_legs_same_lifecycle():
    engine, db, account = setup_db()
    account.identity = {**account.identity, "environment": "demo"}
    row = plan(db, account, "plan-1")
    cmd = command(db, account, row.id, "cmd-1", {"action": "open", "symbol": "EURUSD"})
    order = {"ticket": "7", "symbol": "EURUSD", "order_type": "buy", "open_time": "2026-01-02 10:00:00"}
    record_event(db, account, event_id="event-1", kind="command_succeeded",
                 payload={"result": {"order": order}}, plan_id=row.id, command_id=cmd.id)
    links = list(db.scalars(select(m.PlanOrderReference)))
    assert len(links) == 1
    assert (links[0].ticket, links[0].symbol, links[0].opened) == ("7", "EURUSD", "2026-01-02 10:00:00")
    assert links[0].relation == "opened_by_plan"
    engine.dispose()


def test_unknown_open_receipt_does_not_establish_order_origin():
    engine, db, account = setup_db()
    row = plan(db, account, "plan-unknown")
    cmd = command(db, account, row.id, "cmd-unknown", {"action": "open", "symbol": "EURUSD"})
    order = {"ticket": "7", "symbol": "EURUSD", "order_type": "buy", "open_time": "2026-01-02 10:00:00"}
    record_event(db, account, event_id="event-unknown", kind="command_unknown",
                 payload={"result": {"order": order}}, plan_id=row.id, command_id=cmd.id)
    assert list(db.scalars(select(m.PlanOrderReference))) == []
    engine.dispose()


def test_append_only_unknown_bridge_receipt_does_not_establish_order_relation():
    engine, db, account = setup_db()
    row = plan(db, account, "plan-late-receipt")
    command(db, account, row.id, "cmd-late-receipt", {"action": "open", "symbol": "EURUSD"})
    order = {"ticket": "7", "symbol": "EURUSD", "order_type": "buy", "open_time": "2026-01-02 10:00:00"}
    record_event(db, account, event_id="receipt-unknown", kind="bridge_receipt",
                 payload={"state": "unknown", "evidence": {"order": order}},
                 plan_id=row.id, command_id="cmd-late-receipt")
    assert list(db.scalars(select(m.PlanOrderReference))) == []
    engine.dispose()


def test_open_position_uses_broker_time_when_open_time_is_omitted():
    engine, db, account = setup_db()
    account.identity = {**account.identity, "environment": "demo"}
    row = plan(db, account, "plan-broker-time")
    cmd = command(db, account, row.id, "cmd-broker-time", {"action": "open", "symbol": "EURUSD"})
    order = {"ticket": "12", "symbol": "EURUSD", "order_type": "buy",
             "status": "position", "broker_time": "2026.01.02 10:00:00"}
    record_event(db, account, event_id="event-broker-time", kind="command_succeeded",
                 payload={"result": {"order": order}}, plan_id=row.id, command_id=cmd.id)
    ref = db.scalar(select(m.PlanOrderReference))
    assert ref.opened == "2026-01-02 10:00:00"
    engine.dispose()


def test_ticket_target_requires_one_known_opening_lifecycle():
    engine, db, account = setup_db()
    account.identity = {**account.identity, "environment": "demo"}
    account.snapshot = {"orders": [], "history": []}
    row = plan(db, account, "plan-target")
    for ident, opened in (("archive-1", "2026-01-02 10:00:00"), ("archive-2", "2026-01-03 10:00:00")):
        db.add(m.ArchiveOrder(id=ident, account_id=account.id, ticket="7", kind="closed",
                              symbol="EURUSD", opened=opened, ended="2026-01-04 10:00:00", facts={}))
    db.flush()
    cmd = command(db, account, row.id, "cmd-target", {"action": "close", "ticket": "7", "symbol": "EURUSD"})
    record_event(db, account, event_id="event-target", kind="command_accepted",
                 payload={}, plan_id=row.id, command_id=cmd.id)
    refs = list(db.scalars(select(m.PlanOrderReference)))
    assert len(refs) == 1
    assert refs[0].opened is None
    assert refs[0].relation == "referenced_by_plan"
    engine.dispose()


def test_ticket_target_resolves_when_archive_proves_single_opening():
    engine, db, account = setup_db()
    row = plan(db, account, "plan-target-exact")
    db.add(m.ArchiveOrder(id="archive-one", account_id=account.id, ticket="8", kind="closed",
                          symbol="XAUUSD", opened="2026-01-02 10:00:00", ended="2026-01-04 10:00:00", facts={}))
    db.flush()
    cmd = command(db, account, row.id, "cmd-target-exact", {"action": "close", "ticket": "8", "symbol": "XAUUSD"})
    record_event(db, account, event_id="event-target-exact", kind="command_accepted",
                 payload={}, plan_id=row.id, command_id=cmd.id)
    ref = db.scalar(select(m.PlanOrderReference))
    assert ref.opened == "2026-01-02 10:00:00"
    engine.dispose()


def test_plan_history_links_only_exact_lifecycle_and_sums_partial_closes():
    engine, db, account = setup_db()
    row = plan(db, account, "plan-history")
    db.get(m.Revision, (row.id, 1)).spec = {"title": "EURUSD 计划", "steps": []}
    db.add(m.PlanOrderReference(id="ref-exact", account_id=account.id, plan_id=row.id,
        step_id="entry", ticket="9", symbol="EURUSD", order_type="buy",
        opened="2026-02-01 10:00:00", relation="opened_by_plan", evidence_kind="command_succeeded",
        evidence_id="event-9"))
    for ident, ended, profit in (("close-a", "2026-02-02 10:00:00", "6"),
                                 ("close-b", "2026-02-03 10:00:00", "4")):
        db.add(m.ArchiveOrder(id=ident, account_id=account.id, ticket="9", kind="closed",
            symbol="EURUSD", opened="2026-02-01 10:00:00", ended=ended,
            facts={"profit": profit, "commission": "-1", "swap": "0", "sources": ["bridge"]}))
    # A reused ticket on another opening lifecycle must stay outside the plan.
    db.add(m.ArchiveOrder(id="reused", account_id=account.id, ticket="9", kind="closed",
        symbol="EURUSD", opened="2026-01-01 10:00:00", ended="2026-02-04 10:00:00",
        facts={"profit": "100", "commission": "0", "swap": "0", "sources": ["bridge"]}))
    db.flush()
    result = history(db, account, PlanHistoryQuery(account_id=account.id))
    assert result["coverage"] == {"closed_orders": 3, "linked_orders": 2,
        "unlinked_orders": 1, "ambiguous_orders": 0, "plans_with_linked_orders": 1}
    assert result["items"][0]["order_count"] == 2
    assert result["items"][0]["net"] == "8.0000000000"
    assert result["items"][0]["net_complete"] is True
    row.state = "archived"
    db.add(m.Event(id="archived-after-fill", account_id=account.id, source_key="archived-after-fill",
                   plan_id=row.id, kind="plan_archived", occurred_at=1770200000000,
                   observed_at=1770200000000, payload={}))
    db.flush()
    archived = history(db, account, PlanHistoryQuery(account_id=account.id))["items"][0]
    assert archived["archived_at"] and archived["ended"] is None
    assert archived["last_close_at"] == "2026-02-03 10:00:00"
    engine.dispose()


def test_plan_history_keeps_archived_untriggered_plan_without_fake_pnl():
    engine, db, account = setup_db()
    row = plan(db, account, "plan-no-fill")
    row.state = "archived"
    db.add(m.Event(id="expired-no-fill", account_id=account.id, source_key="expired-no-fill",
                   plan_id=row.id, kind="plan_expired", occurred_at=1770000000000,
                   observed_at=1770000000000,
                   payload={"reason": "entry_deadline", "existing_positions_unchanged": True}))
    db.flush()
    result = history(db, account, PlanHistoryQuery(account_id=account.id,
                                                   start="2026-01-01", end="2027-01-01"))
    assert result["coverage"]["plans_with_linked_orders"] == 0
    assert len(result["items"]) == 1
    item = result["items"][0]
    assert item["traded"] is False
    assert item["outcome"] == "未触发 · 到期结束"
    assert item["order_count"] == 0 and item["net"] is None and item["net_complete"] is False
    engine.dispose()


def test_plan_history_marks_voided_archived_plan_without_counting_pnl():
    engine, db, account = setup_db()
    row = plan(db, account, "plan-voided")
    row.state = "archived"
    db.add(m.Event(id="voided-plan", account_id=account.id, source_key="voided-plan",
                   plan_id=row.id, kind="plan_archived", occurred_at=1770000000000,
                   observed_at=1770000000000, payload={"version": 1, "reason": "voided"}))
    db.flush()
    assert not history(db, account, PlanHistoryQuery(account_id=account.id))["items"]
    result = history(db, account, PlanHistoryQuery(account_id=account.id, include_voided=True))
    item = next(item for item in result["items"] if item["plan_id"] == row.id)
    assert history(db, account, PlanHistoryQuery(account_id=account.id, outcome="voided")) == result
    assert not history(db, account, PlanHistoryQuery(account_id=account.id, outcome="closed"))["items"]
    assert item["outcome"] == "已作废" and item["traded"] is False
    engine.dispose()


def test_voided_plan_with_fill_evidence_is_not_relabelled_as_no_trade():
    engine, db, account = setup_db()
    row = plan(db, account, "plan-voided-filled")
    row.state = "archived"
    db.add(m.Event(id="voided-filled-plan", account_id=account.id, source_key="voided-filled-plan",
                   plan_id=row.id, kind="plan_archived", occurred_at=1770000000000,
                   observed_at=1770000000000, payload={"version": 1, "reason": "voided"}))
    db.add(m.PlanOrderReference(id="voided-fill-ref", account_id=account.id, plan_id=row.id,
        step_id="entry", ticket="90", symbol="EURUSD", order_type="buy",
        opened="2026-02-01 10:00:00", relation="opened_by_plan", evidence_kind="command",
        evidence_id="open-command"))
    db.flush()
    result = history(db, account, PlanHistoryQuery(account_id=account.id))
    assert all(item["plan_id"] != row.id or item["traded"] for item in result["items"])
    engine.dispose()


def test_plan_history_with_ambiguous_plan_evidence_excludes_order_from_both():
    engine, db, account = setup_db()
    first, second = plan(db, account, "plan-a"), plan(db, account, "plan-b")
    for idx, row in enumerate((first, second)):
        db.add(m.PlanOrderReference(id=f"ref-{idx}", account_id=account.id, plan_id=row.id,
            step_id="holding", ticket="10", symbol="XAUUSD", order_type="sell",
            opened="2026-02-01 10:00:00", relation="managed_by_plan", evidence_kind="attachment",
            evidence_id=f"event-{idx}"))
    db.add(m.ArchiveOrder(id="close-amb", account_id=account.id, ticket="10", kind="closed",
        symbol="XAUUSD", opened="2026-02-01 10:00:00", ended="2026-02-02 10:00:00",
        facts={"profit": "15", "commission": "0", "swap": "0", "sources": ["bridge"]}))
    db.flush()
    result = history(db, account, PlanHistoryQuery(account_id=account.id))
    assert result["items"] == []
    assert result["coverage"]["ambiguous_orders"] == 1
    assert result["coverage"]["linked_orders"] == 0
    engine.dispose()


def test_plan_history_does_not_label_workbook_profit_as_complete_net():
    engine, db, account = setup_db()
    row = plan(db, account, "plan-workbook")
    db.add(m.PlanOrderReference(id="ref-workbook", account_id=account.id, plan_id=row.id,
        step_id="entry", ticket="11", symbol="EURUSD", order_type="buy",
        opened="2026-02-01 10:00:00", relation="opened_by_plan", evidence_kind="command_succeeded",
        evidence_id="event-workbook"))
    db.add(m.ArchiveOrder(id="workbook-close", account_id=account.id, ticket="11", kind="closed",
        symbol="EURUSD", opened="2026-02-01 10:00:00", ended="2026-02-02 10:00:00",
        facts={"profit": "15", "sources": ["workbook"]}))
    db.flush()
    result = history(db, account, PlanHistoryQuery(account_id=account.id))
    assert result["items"][0]["net"] is None
    assert result["items"][0]["net_complete"] is False
    engine.dispose()


def test_migration_backfills_verified_successful_open_command():
    engine, db, account = setup_db()
    row = plan(db, account, "plan-migration")
    order = {"ticket": "18", "symbol": "EURUSD", "order_type": "buy",
             "status": "position", "broker_time": "2026.01.02 10:00:00"}
    command(db, account, row.id, "cmd-migration", {"action": "open", "symbol": "EURUSD"},
            result={"order": order})
    db.commit()

    migration_path = Path(__file__).parents[2] / "migrations/versions/bk65_trading_order_links.py"
    spec = importlib.util.spec_from_file_location("bk65_trading_order_links_test", migration_path)
    migration = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(migration)
    with engine.begin() as connection:
        migration.op = Operations(MigrationContext.configure(connection))
        migration.upgrade()

    ref = db.scalar(select(m.PlanOrderReference))
    assert ref is not None
    assert (ref.plan_id, ref.ticket, ref.opened, ref.evidence_kind) == (
        row.id, "18", "2026-01-02 10:00:00", "command_succeeded")
    engine.dispose()


def test_position_identity_proves_multiple_plans_and_counts_realizations_once():
    from alerts.trading import positions
    from alerts.trading.schemas import GroupQuery, PositionQuery

    engine, db, account = setup_db()
    a, b = plan(db, account, "opening"), plan(db, account, "manager")
    opened = "2026-02-01 10:00:00"
    anchor = dict(ticket="123", symbol="EURUSD", order_type="sell", open_time=opened, open_price="1.10",
                  lots="0.10", sl="1.103", status="position", tp="0", broker_time=opened)
    cmd = command(db, account, a.id, "origin", {"action": "open", "symbol": "EURUSD"}, {"order": anchor})
    positions.fill(db, cmd, anchor)
    pos = db.scalar(select(m.Position))
    old = db.scalar(select(m.Assignment))
    old.ended_at = old.started_at + 5
    db.flush()
    db.add(m.Assignment(account_id=account.id, position_id=pos.id, plan_id=b.id, version=1,
                        generation=2, started_at=old.ended_at))
    pos.remaining_lots = "0.05"
    for pid in (a.id, b.id):
        db.add(m.PlanOrderReference(id="ref-"+pid, account_id=account.id, plan_id=pid, ticket="123",
            symbol="EURUSD", order_type="sell", opened=opened, relation="managed_by_plan",
            evidence_kind="attachment", evidence_id="event-"+pid))
    db.add(m.ArchiveOrder(id="leg", account_id=account.id, ticket="123", kind="closed", symbol="EURUSD",
        opened=opened, ended="2026-02-03 12:00:00", facts={"profit":"30","commission":"-1","swap":"0",
            "sources":["bridge"],"side":"sell","open_price":"1.10","lots":"0.05"}))
    db.flush()
    result = history(db, account, PlanHistoryQuery(account_id=account.id))
    assert result["coverage"]["linked_orders"] == 1
    assert result["net"] == "29.0000000000"
    assert {item["relation"] for item in result["items"]} == {"opened", "managed"}
    group = positions.get_group(db, account, GroupQuery(account_id=account.id, group_id=pos.group_id))
    assert group["net"] == result["net"]
    assert group["items"][0]["manager_plan_id"] == b.id
    assert group["items"][0]["source_plan_id"] == a.id
    assert positions.list_positions(db, account, PositionQuery(account_id=account.id, plan_id=b.id))["items"]
    # A second handoff must not multiply money or disappear across page boundaries.
    c = plan(db, account, "third-manager")
    current = db.scalar(select(m.Assignment).where(m.Assignment.ended_at.is_(None)))
    current.ended_at = current.started_at + 1
    db.flush()
    db.add(m.Assignment(account_id=account.id, position_id=pos.id, plan_id=c.id, version=1,
                        generation=3, started_at=current.ended_at))
    incomplete = m.ArchiveOrder(id="leg2", account_id=account.id, ticket="123", kind="closed",
        symbol="EURUSD", opened=opened, ended="2026-02-04 11:00:00",
        facts={"profit":"2", "swap":"0", "sources":["bridge"], "side":"sell", "open_price":"1.10", "lots":"0.01"})
    pos.remaining_lots = "0.04"
    db.add(incomplete)
    db.flush()
    participants = []
    for page in range(3):
        response = history(db, account, PlanHistoryQuery(account_id=account.id, cursor=page, limit=1))
        assert response["next_cursor"] == (page+1 if page<2 else None)
        item, = response["items"]
        participants.append(item["plan_id"])
        assert item["net"] is None and not item["net_complete"]
        assert response["realized_count"] == 2 and response["net"] is None
        holding, = item["positions"]
        assert [g["plan_id"] for g in holding["assignments"]] == [a.id, b.id, c.id]
    assert set(participants) == {a.id, b.id, c.id}
    prior = history(db, account, PlanHistoryQuery(account_id=account.id, end="2026-02-04"))
    assert prior["net"] == "29.0000000000" and prior["realized_count"] == 1
    incomplete.facts = {**incomplete.facts, "commission":"-0.5"}
    db.flush()
    complete = history(db, account, PlanHistoryQuery(account_id=account.id))
    group = positions.get_group(db, account, GroupQuery(account_id=account.id, group_id=pos.group_id))
    assert complete["net"] == group["net"] == "30.5000000000"
    assert group["quantity_complete"] and group["realized_count"] == 2
    engine.dispose()


def test_read_only_inventory_then_resume_verified_history_without_authority():
    from scripts.oms_history_links import audit

    engine, db, account = setup_db()
    row = plan(db, account, "p")
    other = plan(db, account, "other")
    for ident in ("a", "b", "c", "d"):
        order = dict(ticket=ident, symbol="EURUSD", order_type="sell", status="position",
                     broker_time="2026.01.01 10:00:00", open_price="1.1")
        if ident == "c":
            del order["broker_time"]
        cmd = command(db, account, row.id, ident, {"action":"open", "symbol":"EURUSD"}, {"order":order})
        cmd.step_id = ident
        if ident == "d":
            cmd.state = "unknown"
        db.flush()
    db.add(m.PlanOrderReference(id="old", account_id=account.id, plan_id=other.id,
        ticket="b", symbol="EURUSD", opened="2026-01-01 10:00:00", relation="opened_by_plan",
        evidence_kind="command_succeeded", evidence_id="old"))
    db.commit()
    first = audit(db, account.id, limit=1)
    assert first["plans"] == 2 and first["pending"] == 1 and first["candidates"] == ["a"]
    assert list(db.scalars(select(m.PlanOrderReference.id))) == ["old"]
    assert audit(db, account.id, apply=True, limit=1)["inserted"] == 1
    db.commit()
    rest = audit(db, account.id, apply=True, after=first["next"])
    assert rest["ambiguous"] == ["b"] and rest["incomplete"] == ["c"]
    assert rest["next"] is None and rest["inserted"] == 0
    assert audit(db, account.id, apply=True)["inserted"] == 0
    assert len(list(db.scalars(select(m.PlanOrderReference)))) == 2
    assert not db.scalar(select(m.Assignment)) and not db.scalar(select(m.Position))
    assert len(list(db.scalars(select(m.Command)))) == 4
    db.close()
    engine.dispose()


def test_cancelled_pending_reference_is_not_a_fill():
    engine, db, account = setup_db()
    row = plan(db,account,"cancelled")
    row.state="archived"
    db.add(m.PlanOrderReference(id="pending-ref",account_id=account.id,plan_id=row.id,
        step_id="entry",ticket="43",symbol="EURUSD",order_type="sell_limit",
        opened="2026-02-01 10:00:00",relation="opened_by_plan",evidence_kind="command_succeeded",
        evidence_id="pending-confirmed"))
    db.add(m.Event(id="cancelled-end",account_id=account.id,source_key="cancelled",
        plan_id=row.id,kind="plan_expired",observed_at=1770000000000,payload={"entry_cancelled": True}))
    db.flush()
    item,=history(db,account,PlanHistoryQuery(account_id=account.id))["items"]
    assert not item["traded"] and item["net"] is None and item["outcome"]=="未成交 · 挂单已撤销"
    engine.dispose()


def test_status_filter_uses_codes_even_after_translation_and_voiding():
    from alerts.trading.plan_outcome import matches_outcome, outcome_code

    for reason, code, query in [
        ("user_cancelled", "user_cancelled", "cancelled"),
        ("user_stopped", "user_stopped", "cancelled"),
        ("entry_refused", "entry_refused", "rejected"),
        ("entry_deadline", "unfilled", "unfilled"),
        ("verified_flat", "closed", "closed"),
    ]:
        assert outcome_code("plan_expired", {"reason": reason}) == code
        item = dict(outcome_code=code, outcome="翻译不参与筛选")
        assert matches_outcome(item, query)
        assert matches_outcome(item, "unfilled") == (code != "closed")
        assert not matches_outcome(dict(item, voided=True), query)
        assert matches_outcome(dict(item, voided=True), "voided")
    assert outcome_code("plan_expired", {"reason": "user_cancelled", "ticket": "1",
                                          "entry_cancelled": True}) == "withdrawn"
    assert outcome_code("plan_expired", {}) == "ended"
    assert not matches_outcome({"outcome_code": "partial"}, "closed")


def test_workflow_and_history_keep_transfer_result_after_void():
    from alerts.trading.workflow import read
    engine, db, account = setup_db()
    row = plan(db, account, "old-manager")
    row.state = "transferred"
    db.add(m.Event(account_id=account.id, source_key="transfer", plan_id=row.id,
                   kind="position_transferred", observed_at=1770000000000,
                   payload={"to_plan": "new-manager", "lots": "0.08"}))
    db.flush()
    projected = read(db, account, row.id)[0]["workflow"]
    assert projected["transfer_targets"] == ["new-manager"]
    assert projected["outcome_code"] == "transferred"
    item, = history(db, account, PlanHistoryQuery(account_id=account.id, outcome="transferred"))["items"]
    assert item["outcome_code"] == projected["outcome_code"]
    row.state = "archived"
    db.add(m.Event(account_id=account.id, source_key="void", plan_id=row.id,
                   kind="plan_archived", observed_at=1770000000100, payload={"reason": "voided"}))
    db.flush()
    assert not history(db, account, PlanHistoryQuery(account_id=account.id))["items"]
    item, = history(db, account, PlanHistoryQuery(account_id=account.id, outcome="voided"))["items"]
    assert item["voided"] and item["outcome_code"] == "transferred" and item["outcome"] == "已作废"
    db.close()
    engine.dispose()


def test_withdrawal_evidence_and_unknown_end():
    from alerts.trading.plan_outcome import matches_outcome, withdrawal_reason
    assert not matches_outcome(dict(outcome_code="ended", traded=False), "unfilled")
    payload = {"ticket": "123", "entry_cancelled": True}
    fact = dict(ticket="123", confirmed=True, filled=False, reason="entry_cancelled")
    assert withdrawal_reason(payload, [fact], {}, 1) is None
    assert withdrawal_reason(payload, [fact], {"cancel_entry": 2}, 1) is None
    assert withdrawal_reason(payload, [fact], {"cancel_entry": 1}, 1) == "manual"
    assert withdrawal_reason(payload, [dict(fact, reason="entry_expired")], {}, 1) == "deadline"
    assert withdrawal_reason(payload, [dict(fact, ticket="999")], {"cancel_entry": 1}, 1) is None


def test_deadline_withdrawal_survives_archival_in_history_and_workflow():
    from alerts.trading.workflow import read
    engine, db, account = setup_db()
    row = plan(db, account, "cancelled-entry")
    row.state = "expired"
    db.add(m.ConditionState(plan_id=row.id, version=1, step_id="entry",
                            evidence=dict(ticket="7", reason="entry_expired", confirmed=True, filled=False)))
    db.add(m.Event(account_id=account.id, source_key="cancelled", plan_id=row.id,
                   kind="plan_expired", observed_at=1770000000000, payload={"entry_cancelled": True, "ticket": "7"}))
    db.flush()
    assert read(db, account, row.id)[0]["workflow"]["withdrawal_reason"] == "deadline"
    row.state = "archived"
    db.add(m.Event(account_id=account.id, source_key="archive", plan_id=row.id,
                   kind="plan_archived", observed_at=1770000001000, payload={}))
    db.flush()
    item, = history(db, account, PlanHistoryQuery(account_id=account.id, outcome="cancelled"))["items"]
    assert item["withdrawal_reason"] == "deadline"
    engine.dispose()
