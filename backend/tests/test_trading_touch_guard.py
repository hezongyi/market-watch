"""The capture candle belongs to a fill, independently of its siblings."""

from copy import deepcopy
from decimal import Decimal as D

import pytest
from alerts.config import settings
from alerts.storage import now_ms
from alerts.trading import bridge, inputs, management
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.candle_capture import capture_period
from test_trading_candle_capture import capture_setup as capture_setup
from test_trading_entry_modes import prepare_deferred, start_deferred

from adapters.mt4.agent.journal import canonical
from adapters.mt4.agent.mock import MockTerminal


@pytest.mark.parametrize("result", ["tighten", "looser", "no_clock", "disabled"])
def test_two_touch_guards(capture_setup, tmp_path, monkeypatch, result):
    db, acct, prior, old, samples, at = capture_setup
    old.state = "expired"
    db.get(m.Plan, prior["id"]).state = "archived"
    monkeypatch.setattr(settings, "oms_touch_accounts", frozenset({acct.id}))
    acct.snapshot = dict(acct.snapshot, pending_gtc_v1=True, file_pending_gtc_v1=True)
    from alerts import runtime_health
    from alerts.storage import Preference

    heartbeat = db.get(Preference, runtime_health.key("trading_management"))
    heartbeat.value = {**heartbeat.value, "watermark": {"workflow": 12}}
    acct.snapshot = dict(acct.snapshot, gateway_workflow=12)
    body = deepcopy(prior["spec"])
    body.pop("entry_deadline")
    body.update(
        schema_version=2,
        management_end="until_flat",
        expires_at=None,
        entry_policy=dict(mode="touch_v1", parts=2),
    )
    step = body["steps"][0]
    step["module"] = "entry"
    step["intent"].update(entry_policy="candle_capture_v2")
    step["condition"]["capture"].update(protect_fill=result != "disabled", max_chase_atr="0.3")
    start, end = capture_period(at, "H4", "ny17")
    samples[0].update(reference_end=start, current_bar_start=start, current_bar_end=end)
    samples[0]["reference_bar"].update(complete=True)
    plan = prepare_deferred(db, acct, body)
    start_deferred(db, acct, plan)
    terminal = MockTerminal(
        tmp_path / "touch-guard.db",
        {k: v for k, v in acct.snapshot.items() if k != "gateway_workflow"},
    )

    def sync(snap):
        bridge.sync(
            db,
            acct,
            1,
            s.Snapshot.model_validate(dict(snap, sequence=acct.sequence + 1, captured_at=now_ms())),
        )

    def execute():
        frame = bridge.dispatch(db, acct, 1)
        assert frame
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(terminal.execute(frame)))
        sync(terminal.snapshot())
        return frame["payload"]

    try:
        for _ in range(2):
            management.tick(db, acct)
            assert execute()["order_type"] == "sell_stop"
        monkeypatch.setattr(settings, "oms_touch_accounts", frozenset())
        monkeypatch.setattr(
            "alerts.trading.order_target.verified_fill_time",
            lambda *a, **kw: None if result == "no_clock" else start - 1000,
        )
        snap = terminal.snapshot()
        for order in snap["orders"]:
            order.update(status="position", order_type="sell")
            order.pop("gtc")
        with terminal.db:
            terminal.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
        sync(snap)

        def confirmed(db, binding, left, **kwargs):
            assert left == capture_period(start - 1000, "H4", "ny17")[0]
            return dict(
                bar=dict(
                    start=left,
                    end=start,
                    source_confirmed=True,
                    complete=True,
                    high="1.10200" if result == "looser" else "1.10050",
                    low="1.08800",
                ),
                atr="0.00100",
                history_revision=1,
            )

        monkeypatch.setattr(inputs, "candle_capture_bar", confirmed)
        if result == "tighten":
            tickets = []
            for _ in range(2):
                management.tick(db, acct)
                payload = execute()
                assert payload["action"] == "modify" and D(payload["sl"]) == D("1.1008")
                tickets.append(payload["ticket"])
            assert sorted(tickets) == sorted(o["ticket"] for o in snap["orders"])
        for _ in range(2):
            management.tick(db, acct)
            assert not bridge.dispatch(db, acct, 1)
        rows = [
            r.evidence
            for r in db.query(m.ConditionState).filter_by(plan_id=plan["id"])
            if r.evidence.get("position_id")
        ]
        assert len(rows) == 2
        for facts in rows:
            if result == "disabled":
                assert not facts.get("fill_guard")
            elif result == "no_clock":
                assert facts["guard_waiting"] == "trigger_candle_unavailable"
            else:
                assert facts["fill_guard"]["state"]["protection_status"] == (
                    "done" if result == "tighten" else "no_improvement"
                )
    finally:
        terminal.close()
