from decimal import Decimal

from alerts.simulation.example import START, validation_fixture
from alerts.simulation.sandbox import execute


def test_ordered_historical_ticks_and_cutoff():
    data = dict(
        validation_fixture(),
        origin="historical",
        until=START + 3000,
        confirmed_until=START + 3000,
        terms_as_of=START,
        sequence_complete=True,
    )
    data["ticks"] = [
        dict(at=START, bid="1.10000", ask="1.10010", sequence=11),
        dict(at=START + 1000, bid="1.10190", ask="1.10200", sequence=12),
        dict(at=START + 3000, bid="1.10800", ask="1.10810", sequence=13),
    ]

    def run():
        return execute(dict(action="replay", frozen=data))["cases"][0]

    held = run()
    assert held["outcome"] == "passed"
    assert [o["status"] for o in held["evidence"][-1]["orders"]] == ["position"] * 3
    data["ticks"].pop()
    assert run()["evidence"][-1]["orders"] == held["evidence"][-1]["orders"]
    data["ticks"][1].update(bid="1.10189", ask="1.10199")
    assert run()["outcome"] == "not_triggered"
    data["ticks"][1].pop("ask")
    assert run()["outcome"] == "unknown"


def test_investigation_does_not_infer_fills_or_event_order():
    from alerts.simulation.history import diagnose

    def reason(**event):
        return diagnose([dict({"kind": "plan_control"}, **event)], [])

    assert "已启动" in reason(control="activate")[1]
    assert reason(kind="command_rejected")[0] == "failed"
    assert "距离" in reason(code="INVALID_STOPS")[1]
    assert "未决" in reason(kind="command_unknown", command=1)[1]
    assert "顺序" in reason(kind="command_succeeded", unordered=True)[1]
    assert "触发侧" in reason(kind="command_succeeded", verified=True, status="pending")[1]
    assert diagnose([], [])[0] == "unknown"


def test_practice_cursor_never_has_synthetic_quotes_or_orders():
    import pytest
    from alerts.capabilities.context import CapabilityError
    from alerts.simulation.sessions import SimulationRequest, run

    bar = dict(start=START - 60000, end=START, open="1.2", low="1.1", high="1.3", close="1.25")
    page = dict(symbol="EURUSD", balance=4000, at=START, bars=[bar])
    result = execute(dict(action="create", page=page))
    assert "error" not in result
    assert not result["state"]["snapshot"]["quotes"]
    assert not result["actions"] and not result["state"]["snapshot"]["orders"]
    assert result["bars"]["H1"][-1]["close"] == "1.25"
    page.update(at=START + 3600000, bars=[])
    advanced = execute(dict(action="advance", checkpoint=result["checkpoint"], page=page))
    assert advanced["checkpoint"]["at"] == page["at"]
    assert not advanced["state"]["snapshot"]["quotes"]
    sid = "2084873e-4a0d-47b5-889a-6f0ab4361590"
    for action in ["target", "quote", "activate", "manual", "approve", "share"]:
        with pytest.raises(CapabilityError):
            run(
                None,
                SimulationRequest(
                    action=action,
                    session_id=sid,
                    account_id="sim-" + sid,
                    idempotency_key=action,
                    version=1,
                ),
                practice=True,
            )


def test_historical_performance_uses_simultaneous_marks_and_signed_fees():
    from alerts.simulation.performance import performance

    def frame(at, profits, status="position"):
        return dict(
            at=at,
            orders=[
                dict(ticket=str(i), status=status, profit=str(profit), lots="0.01")
                for i, profit in enumerate(profits)
            ],
        )

    frames = [frame(10, [140, -40]), frame(12, [-100, 90])]
    costs = {str(i): dict(commission="-2", swap="-0.5", rate="1") for i in range(2)}
    partial = performance(frames, 15, risk="100", settlements=costs)
    assert partial["high"] == "100" and partial["low"] == "-10"
    assert partial["open_lots"] == "0.02" and partial["r_multiple"] is None
    frames.extend([frame(16, [200, 50], "closed"), frame(18, [200, 50], "closed")])
    stats = performance(frames, 20, risk="100", settlements=costs)
    assert stats["r_multiple"] == "2.45" and Decimal(stats["realized"]) == 245
    assert stats["held_ms"] == 6
    assert performance(frames, 20, risk="0", settlements=costs)["r_multiple"] is None
    assert performance(frames, 20, risk="100")["realized"] is None
    assert performance([frame(10, [0], "pending")], 20) is None
