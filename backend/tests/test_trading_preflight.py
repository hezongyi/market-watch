import json
from copy import deepcopy
from io import BytesIO

import pytest
from alerts.trading.acceptance import assess, read_state
from test_trading_commands import snapshot


def test_preflight_distinguishes_weekend_preparation_from_executable_market():
    snap = snapshot().model_dump()
    identity = snap.pop("identity")
    snap["instruments"] *= 3
    snap["instruments"] = [dict(r, symbol=s) for r, s in zip(snap["instruments"], ("EURUSD", "XAUUSD", "USDCAD"))]
    state = dict(identity={**identity, "login": "••••" + identity["login"][-3:]}, snapshot=snap,
                 observed_at=snap["captured_at"], blockers=["ACCOUNT_DISABLED", "TRADING_ALLOWED"])
    local = dict(sampled_at=snap["captured_at"], demo_binding=True,
                 snapshot={"identity_matches": True, "fresh_file": True}, journal={"exists": True, "awaiting_result": 0})
    report = assess(state, identity, at=snap["captured_at"], local=local)
    assert report["prepared"] and not report["ready_for_market_tests"]
    assert all(step["status"] == "not_run" for step in report["execution_log"])
    state["blockers"] = []
    state["snapshot"]["quotes"] = {s: deepcopy(snap["quotes"]["EURUSD"]) for s in ("EURUSD", "XAUUSD", "USDCAD")}
    assert assess(state, identity, at=snap["captured_at"], local=local)["ready_for_market_tests"]
    state["plans"] = [{"state": "approved", "commands": [{"state": "accepted"}]}]
    assert not assess(state, identity, at=snap["captured_at"], local=local)["prepared"]
    state["plans"] = [{"state": "active", "commands": []}]
    assert not assess(state, identity, at=snap["captured_at"], local=local)["prepared"]
    state["plans"] = []
    assert not assess(state, identity, at=snap["captured_at"])["prepared"]
    local["journal"]["awaiting_result"] = 1
    assert not assess(state, identity, at=snap["captured_at"], local=local)["prepared"]
    local["journal"]["awaiting_result"] = 0
    state["identity"]["terminal_id"] = "another-terminal"
    assert not assess(state, identity, at=snap["captured_at"], local=local)["prepared"]


@pytest.mark.parametrize("origin", ["http://example.com", "https://user:password@example.com", "https://example.com?token=secret"])
def test_preflight_rejects_untrusted_origin_before_request(origin):
    with pytest.raises(ValueError):
        read_state(origin, "account", "session=secret")


def test_preflight_reads_queued_commands_on_later_plan_pages(monkeypatch):
    requests = []
    pages = [dict(id="account", generation=1, plans=[dict(state="archived", commands=[])],
                  page=dict(next_plan_offset=20)),
             dict(id="account", generation=1, plans=[dict(state="approved", commands=[dict(state="accepted")])],
                  page=dict(next_plan_offset=None))]

    class Opener:
        def open(self, request, **kwargs):
            requests.append(request)
            return BytesIO(json.dumps(pages.pop(0)).encode())

    monkeypatch.setattr("urllib.request.build_opener", lambda *args: Opener())
    result = read_state("https://example.com", "account", "session=private")
    assert len(requests) == 2 and all(r.get_method() == "GET" for r in requests)
    assert "plan_offset=20" in requests[1].full_url
    assert result["page"]["next_plan_offset"] is None
    assert result["plans"][1]["commands"][0]["state"] == "accepted"
    assert not assess(result, {}, at=1000)["checks"]["no_active_commands"]
