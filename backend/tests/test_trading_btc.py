from decimal import Decimal
from types import SimpleNamespace

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.trading import btc_feed
from alerts.trading.candle_capture import capture_period
from alerts.trading.domain import check_intent
from alerts.trading.order_target import risk_size
from alerts.trading.schemas import Action
from test_trading_commands import intent, snapshot


def test_btc_weekend_chf_risk_is_linear_but_forex_still_needs_fresh_fx():
    snap = snapshot().model_dump()
    at = snap["captured_at"]
    snap["identity"]["currency"] = "CHF"
    rule = {**snap["instruments"][0], "symbol": "BTCUSD", "usd_contract_size": "1",
            "tick_size": "0.1", "tick_value": "0.08624", "margin_per_lot": "8100"}
    snap["instruments"].append(rule)
    snap["quotes"]["BTCUSD"] = dict(bid="47000", ask="47050", observed_at=at)
    acct = SimpleNamespace(identity=snap["identity"], snapshot=snap, enabled=True, observed_at=at)
    order = intent(symbol="BTCUSD", lots="0.01", price="47050", sl="46850", tp="48000",
                   max_loss_usd="2", max_spread="55", max_deviation="5")
    check_intent(acct, order, at, risk_limit="3")
    assert Decimal(risk_size(acct, Action(**order), "47050", "46850", at)) == Decimal("0.01")
    with pytest.raises(CapabilityError) as err:
        check_intent(acct, {**order, "max_loss_usd": "1.99"}, at, risk_limit="3")
    assert err.value.code == "RISK_LIMIT"
    snap["orders"] = [dict(ticket="16", symbol="EURUSD", status="position", open_price="1.10",
                           order_type="buy", sl="1.09", lots="0.01")]
    with pytest.raises(CapabilityError) as err:
        check_intent(acct, order, at, risk_limit="300")
    assert err.value.code == "FX_QUOTE_STALE"


def test_utc_seam_only_uses_closed_minutes(database, monkeypatch):
    end = 1797048000000
    width = 14400000
    assert capture_period(end+60000, "H4", "utc")[0] == end
    binding = SimpleNamespace(timeframe="H4", calendar="utc", composite_id="mt4-btc:test",
                              revision_id="v", history_version_id="v")
    monkeypatch.setattr(btc_feed, "history", lambda *_: SimpleNamespace(id="v", end=end-600000))
    fixed = [dict(start=end-width*i, end=end-width*(i-1), open="47000", low="46990", high="47020",
                  close="47000", observed_minutes=230 if i == 1 else 240) for i in range(16,0,-1)]
    monkeypatch.setattr(btc_feed, "read_artifact", lambda *a, **kw: fixed)
    with database.begin() as db:
        with pytest.raises(CapabilityError):
            btc_feed.closed(db, binding, end-width, end)
        rows = [[t, "47000", "47030", "46960", "47015"] for t in range(end-600000,end,60000)]
        btc_feed.save_minutes(db, "test", rows[:-1], end)
        with pytest.raises(CapabilityError) as pending:
            btc_feed.closed(db, binding, end-width, end)
        assert pending.value.code == "ANALYSIS_INPUT_PENDING"
        btc_feed.save_minutes(db, "test", rows[-1:], end)
        btc_feed.save_minutes(db, "partial", rows[-1:], end)
        btc_feed.save_minutes(db, "partial", rows, end)
        assert len(db.get(btc_feed.Preference, "mt4-btc:partial").value["rows"]) == 10
        btc_feed.save_minutes(db, "test", rows, end)
        assert btc_feed.closed(db, binding, end-width, end)["bar"]["complete"]
        btc_feed.save_minutes(db, "test", rows + [[end, "47000","48000","46000","47015"]], end+60000)
        result = btc_feed.closed(db, binding, end-width, end+60000)
        assert result["bar"]["high"] == "47030"
        assert result["bar"]["observed_minutes"] == 240
        assert Decimal(result["atr"]) > 30


def test_weekend_capture_to_one_executable_command(database, monkeypatch):
    from alerts.trading import acceptance, management, service
    from alerts.trading import models as m
    from alerts.trading import schemas as s

    snap = snapshot().model_dump()
    at = snap["captured_at"]
    snap["identity"].update(broker="Dukascopy", currency="CHF")
    snap["instruments"][0].update(symbol="BTCUSD", usd_contract_size="1", tick_size="0.1", tick_value="0.086")
    snap["quotes"] = {"BTCUSD": dict(bid="47000", ask="47050", observed_at=at, broker_time="native")}
    width = 14400000
    end = at // width * width
    fixed = [dict(start=end-width*i, end=end-width*(i-1), high="47100", low="46900", close="47000",
                  source_confirmed=True, time_closed=True) for i in range(16, 0, -1)]
    monkeypatch.setattr(btc_feed, "history", lambda *_: SimpleNamespace(id="weekend", end=end))
    monkeypatch.setattr(btc_feed, "read_artifact", lambda *a, **kw: fixed)
    with database.begin() as db:
        acct = m.Account(identity=snap["identity"], token_hash="fixture", enabled=True, snapshot=snap,
                         observed_at=at, generation=1, sequence=1)
        db.add(acct)
        db.flush()
        state = service.state(db, acct)
        local = dict(sampled_at=at, demo_binding=True, snapshot={"identity_matches": True, "fresh_file": True},
                     journal={"exists": True, "awaiting_result": 0})
        report = acceptance.assess(state, acct.identity, at=at, local=local, btc_only=True)
        assert report["ready_for_market_tests"] and not report["fx_fresh"], report["checks"]
        assert not acceptance.assess(state, acct.identity, at=at, local=local)["ready_for_market_tests"]
        binding = state["capture_sources"]["BTCUSD"]
        plan = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="save-weekend", spec={
                "title": "Weekend", "expires_at": at + 43200000, "max_account_risk_usd": "4",
                "steps": [{"id": "entry", "condition": {"kind": "candle_capture", "source": "candle_capture_v1",
                    "capture": {**binding, "timeframe": "H4", "max_chase_atr": "0.1"}},
                    "intent": intent(symbol="BTCUSD", order_type="sell_stop", lots="0.01", sl=None, tp=None,
                                     price=None, sizing="risk_budget_usd_v1", entry_policy="candle_capture_v1",
                                     max_spread="55", max_deviation="5", max_loss_usd="4")}] }))
        service.approve_plan(db, acct, s.ApprovePlan(account_id=acct.id, plan_id=plan["id"], version=1,
            digest=plan["digest"], idempotency_key="approve-weekend"))
        service.control_plan(db, acct, s.ControlPlan(account_id=acct.id, plan_id=plan["id"], version=1,
            control="activate", idempotency_key="activate-weekend"))
        management.tick(db, acct)
        management.tick(db, acct)
        cmd = db.query(m.Command).filter_by(plan_id=plan["id"]).one()
        assert cmd.state == "accepted" and cmd.payload["order_type"] == "sell_stop"
        assert Decimal(cmd.payload["price"]) == 46840 and Decimal(cmd.payload["sl"]) == 47160
        assert cmd.payload["lots"] == "0.01"
        result = service.plan_view(db, db.get(m.Plan, plan["id"]))
        assert result["supervision"]["last_evaluated_at"] >= at
        assert result["supervision"]["command_id"] == cmd.id
        assert result["supervision"]["status"] == "pending"
        minute = [end, "47000", "47010", "46900", "47000"]
        btc_feed.save_minutes(db, acct.id, [minute], end + 60000)
        db.flush()
        later = end + 8 * 86400000
        assert btc_feed.retention_start(db, acct.id, later) == end
        revision = db.get(m.Revision, (plan["id"], 1))
        revision.spec = {"steps": [{"condition": {"signal": binding}}]}
        db.flush()
        assert btc_feed.retention_start(db, acct.id, later) == end
        btc_feed.save_minutes(db, acct.id, [[later - 60000, *minute[1:]]], later)
        assert db.get(btc_feed.Preference, "mt4-btc:" + acct.id).value["rows"][0] == minute
