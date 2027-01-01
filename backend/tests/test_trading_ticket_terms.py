"""The approval is for a whole opportunity, including minimum round-trip commissions."""

from decimal import Decimal as D

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.config import TicketTerms, settings
from alerts.storage import now_ms
from alerts.trading import bridge, entry_preparation, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.group_risk import exposure
from test_trading_entry_modes import prepare_deferred, start_deferred
from test_trading_management import roundtrip
from test_trading_touch_execution import account_id as account_id
from test_trading_touch_execution import broker as broker
from test_trading_touch_execution import spec, tick


def configure(monkeypatch, aid, **kwargs):
    monkeypatch.setattr(settings, "oms_ticket_terms", {aid: TicketTerms(**kwargs)})


def manual(aid, lots="0.09"):
    return s.DirectOpen(
        account_id=aid,
        idempotency_key="manual-terms",
        symbol="EURUSD",
        entry_policy=dict(mode="manual_v1", parts=3),
        order_type="buy",
        risk_usd="40",
        sl="1.09700",
        review=dict(observed_at=now_ms(), lots=lots, price="1.10010", rule_version="v1"),
    )


@pytest.mark.parametrize(
    "key,code", [("order_limit", "ORDER_CAPACITY"), ("managed_limit", "MANAGEMENT_CAPACITY")]
)
def test_approval_capacity(database, account_id, broker, monkeypatch, key, code):
    configure(monkeypatch, account_id, **{key: 2})
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = service.save_plan(
            db,
            acct,
            s.SavePlan(
                account_id=acct.id, expected_version=0, idempotency_key="terms", spec=spec()
            ),
        )
        review = entry_preparation.review(db, acct, db.get(m.Plan, draft["id"]))
        assert code in review["issues"]
        with pytest.raises(CapabilityError) as exc:
            service.direct_open(db, acct, manual(account_id))
        assert exc.value.code == code


@pytest.mark.parametrize("manual_order", [True, False])
def test_recheck_capacity(database, account_id, broker, monkeypatch, manual_order):
    with database.begin() as db:
        acct = service.account(db, account_id)
        if manual_order:
            service.direct_open(db, acct, manual(account_id))
        else:
            draft = prepare_deferred(db, acct, spec())
            start_deferred(db, acct, draft)
    tick(database, account_id)
    configure(monkeypatch, account_id, order_limit=2)
    with database.begin() as db:
        acct = service.account(db, account_id)
        assert not bridge.dispatch(db, acct, 1)
        assert db.query(m.Command).one().result["code"] == "ORDER_CAPACITY"


def test_fee_budget(database, account_id, broker, monkeypatch):
    configure(monkeypatch, account_id, order_limit=3, minimum_fee={"EURUSD": "2"})
    body = spec()
    body["steps"][0]["intent"].update(max_loss_usd="23", sizing="risk_budget_usd_v1")
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = prepare_deferred(db, acct, body)
        start_deferred(db, acct, draft)
    limits = []
    for qty in ("0.02", "0.03", "0.03"):
        tick(database, account_id)
        frame, _ = roundtrip(database, account_id, broker)
        assert frame["payload"]["lots"] == qty
        limits.append(D(frame["payload"]["max_loss_usd"]))
    assert sum(limits) <= 23 and limits[0] >= 6
    with database.begin() as db:
        acct = service.account(db, account_id)
        assert exposure(acct, set(), now_ms())[0] == 22
        info = service.direct_open_state(db, acct)["direct_entry"]
        assert info["remaining_slots"] == 0
        assert info["fees"]["EURUSD"]["minimum"] == "2"


def test_fee_fixed_rejected(database, account_id, broker, monkeypatch):
    configure(monkeypatch, account_id, minimum_fee={"EURUSD": "7"})
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = service.save_plan(
            db,
            acct,
            s.SavePlan(
                account_id=acct.id, expected_version=0, idempotency_key="terms", spec=spec()
            ),
        )
        assert (
            "RISK_LIMIT"
            in entry_preparation.review(db, acct, db.get(m.Plan, draft["id"]))["issues"]
        )


def test_manual_fees(database, account_id, broker, monkeypatch):
    configure(monkeypatch, account_id, order_limit=3, minimum_fee={"EURUSD": "3"})
    with database.begin() as db:
        acct = service.account(db, account_id)
        with pytest.raises(CapabilityError) as error:
            service.direct_open(db, acct, manual(account_id, "0.10"))
        assert error.value.code == "REVIEW_CHANGED"
        service.direct_open(db, acct, manual(account_id))
    for _ in range(3):
        frame, _ = roundtrip(database, account_id, broker)
        assert D(frame["payload"]["lots"]) == D(".03")
    with database.begin() as db:
        acct = service.account(db, account_id)
        assert exposure(acct, set(), now_ms())[0] == D("36.9")


def test_other_plan_holds_unsent_slots(database, account_id, broker, monkeypatch):
    configure(monkeypatch, account_id, order_limit=4)
    with database.begin() as db:
        acct = service.account(db, account_id)
        start_deferred(db, acct, prepare_deferred(db, acct, spec()))
    tick(database, account_id)
    roundtrip(database, account_id, broker)
    with database.begin() as db:
        acct = service.account(db, account_id)
        assert len(acct.snapshot["orders"]) == 1
        assert service.direct_open_state(db, acct)["direct_entry"]["remaining_slots"] == 1
        with pytest.raises(CapabilityError) as error:
            service.direct_open(db, acct, manual(account_id, "0.06"))
        assert error.value.code == "ORDER_CAPACITY"


def test_fee_budget_when_minimum_exceeds_step(database, account_id, monkeypatch):
    from alerts.trading.ticket_terms import size_with_fees

    configure(monkeypatch, account_id, minimum_fee={"EURUSD": "3"})
    with database.begin() as db:
        acct = service.account(db, account_id)
        lots, details = size_with_fees(
            acct,
            dict(symbol="EURUSD", lot_step=".01", lot_min=".05", lot_max="5"),
            3,
            D(".12"),
            D(330),
            D(0),
            D(40),
            now_ms(),
            dynamic=True,
        )
        assert lots == D(".10")
        assert details["ticket_fees"] == ["3", "3"]
        assert D(details["worst_risk"]) == 39
