"""Versioned dynamic simulation and existing self-built owner/indicator integration."""

from copy import deepcopy

import pytest
from alerts.storage import CompositeRevision, LiveState, RealtimeMapping, now_ms
from alerts.trading import bridge, inputs, management, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from sqlalchemy import select
from test_composite_chart import populated
from test_composite_quotes import quote_state
from test_trading_commands import intent, snapshot
from test_trading_management import roundtrip

from adapters.mt4.agent.mock import MockTerminal


@pytest.mark.parametrize("session,verified", [
    ("scheduled_open", True), ("scheduled_open", False), ("unknown", False), ("closed", True),
])
def test_existing_self_built_owner_and_frozen_h4_atr(database, monkeypatch, session, verified):
    from alerts.capabilities.context import CapabilityError
    from alerts.composite_series import period

    composite, revision_id, _ = populated(database, monkeypatch)
    at = 200010000
    quote_state(database, revision_id, at, ready=True)
    monkeypatch.setattr('alerts.composite_quotes.session_status', lambda *a: {'market_session': session, 'calendar_verified': verified})
    monkeypatch.setattr('alerts.live_confirmation.health', lambda *a: {})
    with database.begin() as db:
        revision = db.get(CompositeRevision, revision_id)
        binding = s.CompositeATR(composite_id=composite, revision_id=revision_id,
                                 calendar=revision.rules['aggregation_calendar'], boundary='1.12', direction='above')
        start, end = period(at, 'H4', binding.calendar)
        previous = {'frozen_atr': {'h4_start': start, 'h4_end': end, 'atr': '0.01', 'run_id': 'simulation-fixed-origin'}}
        if session != "scheduled_open" or not verified:
            with pytest.raises((ValueError, CapabilityError)):
                inputs.composite_sample(db, binding, previous, at=at)
            return
        current = inputs.composite_sample(db, binding, previous, at=at)
        assert current['threshold'] == '1.123'
        assert current['revision'] == revision_id
        assert current['epoch'] == 3
        assert current['source'] == 'composite_atr03_h4_v1'
        # A frozen H4 ATR is reused, but a dead owner is still rejected.
        db.get(LiveState, db.get(RealtimeMapping, revision.mapping_id).target_dataset_id).connection = 'disconnected'
        with pytest.raises(CapabilityError, match='价格基准') as rejected:
            inputs.composite_sample(db, binding, previous, at=at)
        assert rejected.value.code == 'ANALYSIS_INPUT_PENDING'


def test_dynamic_worker_freezes_observed_root_sizes_and_keeps_execution_quote(database, monkeypatch, tmp_path):
    at = now_ms()
    snap = snapshot()
    terminal = MockTerminal(tmp_path / 'broker.db', snap.model_dump())
    composite, revision_id, _ = populated(database, monkeypatch)
    binding = {'composite_id': composite, 'revision_id': revision_id, 'calendar': 'ny17',
               'boundary': '1.1', 'direction': 'above', 'root_policy': 'submit_observed_h4_demo_v1'}
    with database.begin() as db:
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token('fixture'),
                         enabled=True, snapshot=snap.model_dump(), observed_at=at, generation=1, sequence=1)
        db.add(acct)
        db.flush()
        aid = acct.id
        p = service.save_plan(db, acct, s.SavePlan(account_id=aid, expected_version=0, idempotency_key='save',
            spec={'title': 'dynamic synthetic', 'expires_at': at + 300000, 'max_account_risk_usd': '400',
                  'steps': [{'id': 'entry', 'condition': {'kind': 'cross_above', 'source': 'composite_atr03_h4_v1', 'dynamic': binding},
                             'intent': intent(lots='1.00', sizing='risk_budget_usd_v1')}]}))
        service.approve_plan(db, acct, s.ApprovePlan(account_id=aid, plan_id=p['id'], version=1,
            digest=p['digest'], idempotency_key='approve'))
        service.control_plan(db, acct, s.ControlPlan(account_id=aid, plan_id=p['id'], version=1,
            control='activate', idempotency_key='activate'))
    evidence = {'source': 'composite_atr03_h4_v1', 'price': '1.102', 'threshold': '1.103',
                'threshold_version': 'h4-1', 'observed_at': at, 'epoch': 1, 'mode': 'stream_quote',
                'frozen_atr': {'h4_start': at - 10000, 'atr': '0.01'},
                'root': {'source_id': 'self-built-fixture', 'revision': 'immutable-revision', 'h4_start': at - 10000,
                         'observed_at': at, 'low': '1.09500', 'high': '1.10600'}}
    monkeypatch.setattr(inputs, 'composite_sample', lambda *args, **kw: deepcopy(evidence))
    with database.begin() as db:
        management.tick(db, service.account(db, aid))
        assert db.scalar(select(m.Command)) is None
    def interrupted(*args, **kwargs):
        from alerts.capabilities.context import CapabilityError
        raise CapabilityError("ANALYSIS_INPUT_PENDING", "synthetic outage")
    monkeypatch.setattr(inputs, 'composite_sample', interrupted)
    with database.begin() as db:
        management.tick(db, service.account(db, aid))
        assert db.scalar(select(m.ConditionState)).evidence['frozen_atr'] == evidence['frozen_atr']
    def restored(db, binding, previous, **kwargs):
        assert previous['frozen_atr'] == evidence['frozen_atr']
        return deepcopy(evidence)
    monkeypatch.setattr(inputs, 'composite_sample', restored)
    evidence.update(price='1.104', observed_at=at + 1)
    with database.begin() as db:
        management.tick(db, service.account(db, aid))
        assert db.scalar(select(m.Command)) is None  # Recovery builds a new crossing baseline.
    evidence.update(price='1.102', observed_at=at + 2)
    with database.begin() as db:
        management.tick(db, service.account(db, aid))
    evidence.update(price='1.104', observed_at=at + 3)
    with database.begin() as db:
        management.tick(db, service.account(db, aid))
        cmd = db.scalar(select(m.Command))
        assert cmd.payload['sl'] == '1.09500'
        assert cmd.payload['price'] == '1.10010'  # Execution Ask, never the self-built Bid.
        assert cmd.payload['lots'] == '0.39'
        fact = db.scalar(select(m.Event).where(m.Event.kind == 'command_accepted'))
        assert fact.payload['trigger_evidence']['root']['low'] == '1.09500'
    roundtrip(database, aid, terminal)
    with database() as db:
        from alerts.history_retention import references
        from alerts.storage import HistoryVersion
        version = db.get(CompositeRevision, revision_id).history_version_id
        report = references(db, db.get(HistoryVersion, version).dataset_id)
        assert any(item["kind"] == "trading_plan" for item in report["items"])
    terminal.close()


@pytest.mark.parametrize("short", [False, True])
def test_break_even_uses_actual_entry_and_r_crossing(database, tmp_path, short):
    at = now_ms()
    snap = snapshot()
    terminal = MockTerminal(tmp_path / 'broker.db', snap.model_dump())
    with database.begin() as db:
        acct = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token('fixture'),
                         enabled=True, snapshot=snap.model_dump(), observed_at=at, generation=1, sequence=1)
        db.add(acct)
        db.flush()
        aid = acct.id
        protect = {k: v for k, v in intent().items() if k in {'symbol', 'rule_version', 'max_spread', 'max_deviation', 'max_loss_usd'}}
        protect.update(action='modify', position_step='entry', sl_policy='entry_break_even_v1')
        p = service.save_plan(db, acct, s.SavePlan(account_id=aid, expected_version=0, idempotency_key='save',
            spec={'title': 'R protection', 'expires_at': at + 300000, 'max_account_risk_usd': '400', 'steps': [
                {'id': 'entry', 'intent': intent(order_type='sell', price='1.10000', sl='1.11000', tp='1.08000') if short else intent()}, {'id': 'protect', 'after': 'entry', 'intent': protect,
                 'condition': {'kind': 'cross_above', 'source': 'mt4_r_v1', 'threshold': '1'}}]}))
        service.approve_plan(db, acct, s.ApprovePlan(account_id=aid, plan_id=p['id'], version=1, digest=p['digest'], idempotency_key='approve'))
        service.control_plan(db, acct, s.ControlPlan(account_id=aid, plan_id=p['id'], version=1, control='activate', idempotency_key='activate'))
        management.tick(db, acct)
    roundtrip(database, aid, terminal)
    quotes = [('1.08999', '1.09009'), ('1.08989', '1.08999')] if short else [('1.11000', '1.11010'), ('1.11030', '1.11040')]
    for index, (bid, ask) in enumerate(quotes):
        with database.begin() as db:
            acct = service.account(db, aid)
            acct.snapshot = deepcopy(acct.snapshot)
            acct.snapshot['quotes']['EURUSD'].update(bid=bid, ask=ask, observed_at=at + index)
            management.tick(db, acct)
    with database() as db:
        cmd = db.scalar(select(m.Command).where(m.Command.step_id == 'protect'))
        assert cmd.payload['sl'] == ('1.10000' if short else '1.10010')
    roundtrip(database, aid, terminal)
    with database.begin() as db:
        acct = service.account(db, aid)
        plan = db.get(m.Plan, p['id'])
        cmd = db.scalar(select(m.Command).where(m.Command.step_id == 'protect'))
        assert cmd.state == 'succeeded'
        assert not management.note_blocked_exposure(db, acct, plan, now_ms())
        cmd.result = dict(cmd.result, broker_verified=False)
        assert management.note_blocked_exposure(db, acct, plan, now_ms())
        db.flush()
        from alerts.trading.workflow import confirmed_prior_protection
        positions = list(db.scalars(select(m.Position)))
        orders = {o["ticket"]: o for o in acct.snapshot["orders"]}
        spec = {"steps": [{"id": "protect", "module": "protection", "intent": protect}]}
        facts = {"protect": {"exit_triggered": True}}

        def recovered():
            return confirmed_prior_protection(db, acct, plan, spec, [cmd], facts, positions, orders, now_ms())

        assert not recovered()
        cmd.result = dict(cmd.result, broker_verified=True)
        assert recovered()
        orders[cmd.payload["ticket"]]["sl"] = "1.12"
        assert not recovered()
    terminal.close()


@pytest.mark.parametrize("side,expected_sl", [("buy", "1.09490"), ("sell", "1.10610")])
def test_root_buffer_counts_against_dynamic_budget_and_rechecks_fraction(database, monkeypatch, side, expected_sl):
    from alerts.capabilities.context import CapabilityError
    from test_trading_management import managed_exit

    cid, rid, _ = populated(database, monkeypatch)
    at = now_ms()
    snap = snapshot()
    with database.begin() as db:
        a = m.Account(identity=snap.identity.model_dump(), token_hash=bridge.digest_token("buffer"),
                      enabled=True, snapshot=snap.model_dump(), observed_at=at, generation=1, sequence=1)
        db.add(a)
        db.flush()
        binding = dict(composite_id=cid, revision_id=rid, calendar="ny17", boundary="1.1",
                       direction="below" if side=="sell" else "above", root_policy="submit_observed_h4_demo_v1",
                       stop_buffer="0.00010")
        entry = intent(order_type=side, lots="0.10", max_loss_usd="10", sizing="risk_budget_usd_v1",
                       tp="1.08" if side=="sell" else "1.12")
        for fallback in ["skip_entry", "close_remaining"]:
            plan = service.save_plan(db, a, s.SavePlan(account_id=a.id, expected_version=0, idempotency_key=fallback,
                spec={"title":"buffer", "expires_at":at+90_000, "max_account_risk_usd":"400", "steps":[
                    {"id":"entry","intent":entry,"condition":{"kind":"cross_"+binding["direction"],
                     "source":"composite_atr03_h4_v1","dynamic":binding}},
                    {"id":"half","intent":managed_exit(original_fraction="0.5",small_share_policy=fallback)}]}))
            service.approve_plan(db, a, s.ApprovePlan(account_id=a.id,plan_id=plan["id"],version=1,
                                digest=plan["digest"],idempotency_key="approve"+fallback))
            q = s.SubmitCommand(account_id=a.id,plan_id=plan["id"],version=1,step_id="entry",idempotency_key="enter"+fallback)
            evidence = {"observed_at":at,"root":{"source_id":cid,"revision":rid,"h4_start":at-1000,
                        "observed_at":at,"low":"1.09500","high":"1.10600"}}
            if fallback == "skip_entry":
                with pytest.raises(CapabilityError) as error:
                    service.submit_command(db,a,q,triggered=True,trigger_evidence=evidence)
                assert error.value.code == "SHARE_UNEXECUTABLE"
            else:
                payload = service.submit_command(db,a,q,triggered=True,trigger_evidence=evidence)["payload"]
                assert payload["lots"] == "0.01" and payload["sl"] == expected_sl
