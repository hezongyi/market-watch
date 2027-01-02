"""Drive public trading routes and isolated operations with one independently priced H4 case."""

from decimal import Decimal

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.simulation.example import ACCOUNT
from alerts.simulation.freeze import freeze
from alerts.simulation.interactive import operation
from alerts.simulation.jobs import Request
from alerts.simulation.minute_model import MODEL
from alerts.simulation.sandbox import execute
from alerts.trading import models as m
from alerts.trading import service
from alerts.trading.api import router
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from test_oms_watch_parity import bar, set_history
from test_oms_watch_parity import setup_watch as setup_watch

HEADERS = {
    "X-OMS-" + key: version
    for key, version in {
        "Workflow": "1",
        "Opening": "3",
        "Trend-Pending": "1",
        "Capture-Offset": "1",
        "Candle-Stop": "1",
        "Entry-Editor": "1",
        "Entry": "2",
        "Exit": "2",
        "Scale": "1",
    }.items()
}


def activation(draft, review):
    grant = review["activation"]
    return dict(
        plan_id=draft["id"],
        version=1,
        digest=draft["digest"],
        idempotency_key="start",
        token=grant["token"],
        expires=grant["expires"],
    )


def prices(orders, target):
    assert len(orders) == 3
    assert len({o["ticket"] for o in orders}) == 3
    for order in orders:
        assert order["status"] == "pending" and order["order_type"] == "sell_stop"
        for key, value in dict(open_price=target, sl="1.10000", tp="1.09200", lots="0.01").items():
            assert Decimal(order[key]) == Decimal(value), (key, order[key], value)


def assert_phase(snapshot, index):
    orders = snapshot["orders"]
    if index == 2:
        assert not orders and len(snapshot["history"]) == 3
        return
    assert len(orders) == 3 and all(o["status"] == "position" for o in orders)
    assert all(
        Decimal(o["sl"]) == Decimal("1.10000" if index == 0 else o["open_price"]) for o in orders
    )


BIDS = ("1.09800", "1.09550", "1.09190")


@pytest.mark.parametrize("slope", [False, True])
@pytest.mark.parametrize("history", ["full", "gap", "recent"])
@pytest.mark.parametrize("channel", ["http", "simulation", "quick", "strict", "estimate"])
def test_entrypoint(setup_watch, channel, history, slope):
    rt, spec = setup_watch("demo")
    set_history(rt, history)
    if slope:
        spec["steps"][0]["condition"]["signal"]["points"][1]["price"] = "1.09795"
    target = Decimal("1.09800") - (
        Decimal("0.00005") * {"full": 8, "gap": 4, "recent": 3}[history] if slope else 0
    )
    save = dict(spec=spec, expected_version=0, idempotency_key="save")
    if channel == "quick":
        with rt.factory.begin() as db:
            q = Request(
                account_id=ACCOUNT,
                draft_spec=spec,
                mode="quick",
                origin="start",
                idempotency_key="check",
            )
            frozen = jsonable_encoder(freeze(db, service.account(db, ACCOUNT), q))
        if history == "recent":
            assert frozen["missing"]
        else:
            assert not frozen["missing"]
            report = execute(dict(action="quick", frozen=frozen))
            assert {c["code"]: c["outcome"] for c in report["cases"]} == {
                f"Q0{i}": "passed" for i in range(1, 8)
            }
    elif channel in ("strict", "estimate"):
        page = dict(
            symbol="EURUSD",
            balance=10000,
            at=rt.tape.at,
            allow_gaps=channel == "estimate",
            model=MODEL,
            bars=[bar(t) for t in sorted(rt.tape.minutes["EURUSD"])],
        )
        out = execute(dict(action="create", page=page))

        def op(action, params):
            nonlocal out
            out = execute(dict(action=action, checkpoint=out["checkpoint"], params=params))
            return out.get("result")

        draft = op("save", save)
        if channel == "strict" and history != "full":
            assert "缺少交易柱" in out["error"]
        else:
            review = op("preview", dict(plan_id=draft["id"]))
            assert not review["issues"] and Decimal(review["steps"][0]["price"]) == target
            op("activate", activation(draft, review))
            prices(out["state"]["snapshot"]["orders"], target)
            if not slope and history == "full":
                for i, bid in enumerate(BIDS):
                    t = out["checkpoint"]["at"]
                    out = execute(
                        dict(
                            action="advance",
                            checkpoint=out["checkpoint"],
                            page=dict(page, at=t + 60000, bars=[bar(t, bid)]),
                        )
                    )
                    assert "blocked" not in out and "error" not in out
                    assert_phase(out["state"]["snapshot"], i)
    else:
        if channel == "http":
            with rt.factory.begin() as db:
                db.add(m.Grant(agent_id="mobile-session", account_id=ACCOUNT, write=True))
            app = FastAPI()
            app.include_router(router(lambda: "fixture"))
            with TestClient(app, headers=HEADERS) as client:

                def post(path, **params):
                    return client.post(
                        "/api/trading/" + path, json=dict(account_id=ACCOUNT, **params)
                    )

                result = post("plans", **save)
                if history == "recent":
                    assert result.status_code == 409 and "ANALYSIS_INPUT_PENDING" in result.text
                else:
                    draft = result.raise_for_status().json()
                    review = post("preview-entry", plan_id=draft["id"]).raise_for_status().json()
                    req = activation(draft, review)
                    path = f"plans/{draft['id']}/approve-and-start"
                    result = post(path, **req).raise_for_status().json()
                    assert post(path, **req).raise_for_status().json() == result
        elif history == "recent":
            with pytest.raises(CapabilityError) as exc:
                operation(rt, "save", save)
            assert exc.value.code == "ANALYSIS_INPUT_PENDING"
        else:
            draft = operation(rt, "save", save)
            review = operation(rt, "preview", dict(plan_id=draft["id"]))
            operation(rt, "activate", activation(draft, review))
        if history != "recent":
            assert Decimal(review["steps"][0]["price"]) == target
            rt.pump()
            prices(rt.terminal.snapshot()["orders"], target)
            with rt.factory.begin() as db:
                assert db.query(m.Command).count() == 3
            if not slope and history == "full":
                for i, bid in enumerate(BIDS):
                    rt.tape.advance(rt.tape.at + 60000)
                    rt.tape.quote("EURUSD", bid, str(Decimal(bid) + Decimal("0.00010")))
                    rt.terminal.match("EURUSD", Decimal(bid), Decimal(bid) + Decimal("0.00010"))
                    rt.pump()
                    assert_phase(rt.terminal.snapshot(), i)
            return
    assert not rt.terminal.snapshot()["orders"]
    with rt.factory.begin() as db:
        assert not db.query(m.Command).count()
