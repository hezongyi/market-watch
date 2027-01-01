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
