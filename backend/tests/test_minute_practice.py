from alerts.simulation.example import HOUR, START, example
from alerts.simulation.minute_model import MODEL
from alerts.simulation.sandbox import execute


def bar(t, bid="1.10000", high=None, low=None):
    return dict(
        start=t,
        end=t + 60000,
        open=bid,
        close=bid,
        high=high or bid,
        low=low or bid,
        complete=True,
        source_confirmed=True,
    )


def test_m1_trade_and_ambiguity():
    page = dict(
        symbol="EURUSD",
        balance=10000,
        at=START,
        model=MODEL,
        bars=[bar(t) for t in range(START - 5 * HOUR, START, 60000)],
    )
    out = execute(dict(action="create", page=page))

    def op(action, params=None, **kw):
        nonlocal out
        out = execute(dict(action=action, checkpoint=out["checkpoint"], params=params or {}, **kw))
        assert "error" not in out, out.get("error")
        return out["result"]

    draft = op("save", dict(expected_version=0, idempotency_key="draft", spec=example(True)))
    review = op("preview", dict(plan_id=draft["id"]))
    assert not review["issues"], review["issues"]
    auth = review["activation"]
    op(
        "activate",
        dict(
            plan_id=draft["id"],
            version=1,
            digest=draft["digest"],
            idempotency_key="start",
            token=auth["token"],
            expires=auth["expires"],
        ),
    )
    assert len(out["state"]["snapshot"]["orders"]) == 3
    prior = out

    def move(bars):
        op("advance", page=dict(page, at=bars[-1]["end"], bars=bars))

    move([bar(START, high="1.10300", low="1.09900")])
    assert out["blocked"]["at"] == out["checkpoint"]["at"] == START
    assert all(o["status"] == "pending" for o in out["state"]["snapshot"]["orders"])
    out = prior
    move([bar(START, "1.10250"), bar(START + 60000, "1.10450"), bar(START + 120000, "1.10850")])
    assert "blocked" not in out
    assert not out["state"]["snapshot"]["orders"]
    assert len(out["state"]["snapshot"]["history"]) == 3


def test_ticket_scope_and_ask_exit():
    from decimal import Decimal

    from alerts.simulation.minute_model import transition

    order = dict(
        ticket="A",
        order_type="sell",
        status="position",
        open_price="1.10100",
        sl="1.10300",
        tp="1.09500",
    )
    row = bar(START, "1.10000", "1.10110", "1.09800")
    policy = [(False, Decimal("1.09900"))]
    assert transition(row, [order], {"B": policy}) == (None, None)
    assert transition(row, [order], {"A": policy})[1]
    row["high"] = "1.10290"
    assert transition(row, [order], {}) == (Decimal("1.10290"), None)
    row["low"] = "1.09490"
    assert transition(row, [order], {})[1]


def test_full_handoff_filters_each_position():
    from alerts.simulation.minute_model import assigned_steps

    step = dict(intent=dict(position_step="first"))
    spec = dict(positions={"first": "A", "second": "B"}, steps=[step])
    assert assigned_steps(spec, "A") == [step]
    assert not assigned_steps(spec, "B")
    assert not assigned_steps(spec, None)


def test_reopen_rechecks_before_intraminute_touch(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from alerts.simulation import example as fixture
    from alerts.simulation import minute_model
    from alerts.simulation.market import Tape

    tape = Tape(START)
    tape.quotes["EURUSD"] = dict(observed_at=START - 48 * HOUR)
    order = dict(
        ticket="A",
        order_type="buy_stop",
        status="pending",
        open_price="1.10200",
        sl="1.09000",
        tp="1.11000",
    )
    prices = []
    terminal = SimpleNamespace(
        snapshot=lambda: dict(orders=[order.copy()]),
        match=lambda s, b, a, **kw: prices.append(str(b)),
    )

    def pump():
        order["open_price"] = "1.10400"
        return ["roll"]

    runtime = SimpleNamespace(
        tape=tape, terminal=terminal, pump=pump, factory=SimpleNamespace(begin=nullcontext)
    )
    monkeypatch.setattr(minute_model, "rules", lambda r: ({}, False))
    monkeypatch.setattr(fixture, "heartbeat", lambda db: None)
    monkeypatch.setattr(fixture, "sync", lambda db, terminal: None)
    actions, blocked = minute_model.advance(
        runtime, dict(at=START + 60000, bars=[bar(START, high="1.10300")])
    )
    assert actions == ["roll"] and blocked["at"] == START
    assert set(prices) == {"1.10000"}

    # A opens across a gap while B rolls inside the same minute's range.
    tape.quotes["EURUSD"] = dict(observed_at=START - 48 * HOUR)
    order["open_price"] = "1.09900"
    other = dict(order, ticket="B", open_price="1.10400")
    terminal.snapshot = lambda: dict(orders=[order.copy(), other.copy()])

    def opening():
        order.update(status="position", order_type="buy", open_price="1.10010")
        other.update(open_price="1.10200")
        return ["roll B"]

    runtime.pump = opening
    actions, blocked = minute_model.advance(
        runtime, dict(at=START + 60000, bars=[bar(START, high="1.10300")])
    )
    assert blocked["at"] == START and actions == ["roll B"]
    assert other["status"] == "pending"


def test_optional_gap_resume_keeps_only_observed_quotes():
    page = dict(
        symbol="EURUSD",
        balance=10000,
        at=START,
        model=MODEL,
        bars=[bar(START - 180000), bar(START - 60000)],
    )
    first = execute(dict(action="create", page=page))
    step = dict(at=START + 120000, bars=[bar(START, "1.10100")], allow_gaps=True)
    # A later page cannot change the strict session policy.
    strict = execute(dict(action="advance", checkpoint=first["checkpoint"], page=step))
    assert strict["blocked"]["at"] == START + 60000
    initial = execute(dict(action="create", page=dict(page, allow_gaps=True)))
    checkpoint = initial["checkpoint"]
    assert checkpoint["practice"]["gaps"]["prefix"]["minutes"] == 1
    for end, bars, count in [
        (120000, step["bars"], 1),
        (240000, [], 3),
        (300000, [bar(START + 240000, "1.10200")], 3),
    ]:
        result = execute(
            dict(action="advance", checkpoint=checkpoint, page=dict(at=START + end, bars=bars))
        )
        assert "blocked" not in result
        checkpoint = result["checkpoint"]
        assert checkpoint["at"] == START + end
        assert checkpoint["practice"]["gaps"]["play"]["minutes"] == count
        quote = checkpoint["quotes"]["EURUSD"]
        assert quote["observed_at"] == START + (60000 if end < 300000 else end)
        assert result["state"]["snapshot"]["quotes"]["EURUSD"]["bid"] == quote["bid"]
        assert not result["actions"]


def test_mvp001_h4_short_over_old_anchor_and_minute_gap():
    """Synthetic regression, no broker data. Same order lifecycle as MVP-001."""
    from alerts.composite_series import period

    start = period(START, "H4", "ny17")[0]
    anchors = [start - n * 24 * HOUR for n in (14, 7)]
    bars = [
        bar(a + i * 60000, low="1.09800") for a in [*anchors, start - 4 * HOUR] for i in range(240)
    ]
    page = dict(symbol="EURUSD", balance=10000, at=start, model=MODEL, bars=bars, allow_gaps=True)
    out = execute(dict(action="create", page=page))
    spec = example(False)
    entry = spec["steps"][0]
    entry["condition"]["signal"].update(
        timeframe="H4", points=[dict(start=a, field="low", price="1.09800") for a in anchors]
    )

    def act(action, page=None, **params):
        nonlocal out
        out = execute(dict(action=action, params=params, checkpoint=out["checkpoint"], page=page))
        assert "error" not in out and "blocked" not in out, out.get("error") or out.get("blocked")
        return out["result"]

    draft = act("save", spec=spec, expected_version=0, idempotency_key="draft")
    review = act("preview", plan_id=draft["id"])
    assert not review["issues"], review["issues"]
    auth = review["activation"]
    act(
        "activate",
        plan_id=draft["id"],
        version=1,
        digest=draft["digest"],
        idempotency_key="start",
        token=auth["token"],
        expires=auth["expires"],
    )
    assert len(out["state"]["snapshot"]["orders"]) == 3
    act(
        "advance",
        page=dict(at=start + 180000, bars=[bar(start, "1.09800"), bar(start + 120000, "1.09550")]),
    )
    orders = out["state"]["snapshot"]["orders"]
    assert len(orders) == 3 and all(o["sl"] == o["open_price"] for o in orders)
    act("advance", page=dict(at=start + 240000, bars=[bar(start + 180000, "1.09190")]))
    assert out["checkpoint"]["practice"]["gaps"]["play"]["minutes"] == 1
    assert not out["state"]["snapshot"]["orders"]
    assert len(out["state"]["snapshot"]["history"]) == 3
    assert out["state"]["plans"][0]["state"] == "completed"


def test_practice_window_and_estimate_permission(monkeypatch):
    from types import SimpleNamespace

    import pytest
    from alerts.capabilities.context import CapabilityError
    from alerts.simulation import playback

    version = SimpleNamespace(start=0, end=START, cursor=START)
    monkeypatch.setattr(playback, "verify", lambda *_: (version, "EURUSD"))
    windows = []

    def prices(db, v, left, right):
        windows.append((left, right))
        return [bar(right - 60000)]

    monkeypatch.setattr(playback, "prices", prices)
    params = dict(source="history", balance=10000, frame="H4", at=START)
    q = SimpleNamespace(action="create", params=params)
    _, page = playback.prepare(None, q, {})
    assert not page["allow_gaps"]
    params["allow_gaps"] = True
    with pytest.raises(CapabilityError):
        playback.prepare(None, q, {})
    params["model"] = MODEL
    _, page = playback.prepare(None, q, {})
    assert page["allow_gaps"]
    assert windows == [(START - 28 * playback.DAY, START)] * 2


def test_practice_route_carries_explicit_estimate_policy(database, monkeypatch):
    from types import SimpleNamespace

    from alerts.simulation import playback
    from alerts.trading.api import router
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    version = SimpleNamespace(start=0, end=START, cursor=START)
    monkeypatch.setattr(playback, "verify", lambda *_: (version, "EURUSD"))
    monkeypatch.setattr(playback, "prices", lambda *args: [bar(START - 60000)])
    app = FastAPI()
    app.include_router(router(lambda: "fixture"))
    params = dict(
        source="history", balance=10000, frame="H1", at=START, model=MODEL, allow_gaps=True
    )
    request = dict(action="create", version=0, idempotency_key="estimated", params=params)
    with TestClient(app) as client:
        path = "/api/trading/practice"
        response = client.post(path, json=request)
        assert response.status_code == 200, response.text
        ids = {k: response.json()[k] for k in ("session_id", "account_id")}
        view = (
            client.post(
                path, json=dict(**ids, action="inspect", version=0, idempotency_key="inspect")
            )
            .raise_for_status()
            .json()
        )
        assert view["playback"]["allow_gaps"] is True and view["playback"]["model"] == MODEL
        for invalid in (dict(params, model=None), dict(params, allow_gaps=1)):
            bad = dict(request, idempotency_key="bad", params=invalid)
            assert client.post(path, json=bad).status_code == 409
        assert client.post("/api/trading/simulations", json=request).status_code == 403
