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
