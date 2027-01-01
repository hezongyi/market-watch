"""An absent or changed ticket cannot silently authorize a new entry or completion."""

from decimal import Decimal

import pytest
from alerts.trading import coordination, positions, touch
from alerts.trading import models as m
from test_trading_handoff import external_order
from test_trading_workflow import seed


@pytest.fixture
def entry(database):
    with database.begin() as db:
        acct = seed(db, 2)
        plan = db.query(m.Plan).filter_by(state="active").one()
        db.get(m.Revision, (plan.id, 1)).spec = {"steps": [{"id": "entry"}]}
        original = dict(
            external_order("77"),
            order_type="sell_limit",
            status="pending",
            gtc=True,
            comment="MW:opening",
            open_time="2026.12.15 10:00:00",
        )
        acct.snapshot = dict(acct.snapshot, orders=[dict(original)], history=[])

        def command(key, action, order, state="succeeded"):
            payload = dict(action=action, price=order["open_price"])
            if action == "open":
                payload.update(gtc=True, lots="0.10")
            else:
                payload.update(ticket="77")
            cmd = m.Command(
                id=key,
                account_id=acct.id,
                plan_id=plan.id,
                version=1,
                step_id=key,
                request_id=key,
                intent_hash="a" * 64,
                state=state,
                payload=payload,
                expires_at=acct.observed_at + 10000,
                result=dict(broker_verified=state == "succeeded", order=dict(order)),
            )
            db.add(cmd)
            db.flush()
            return cmd

        opening = command("opening", "open", original)
        part = dict(lots="0.10", cmd=opening.id)
        data = dict(parts=[part], last_confirmed_at=17)
        db.add(
            m.ConditionState(plan_id=plan.id, version=1, step_id="entry", evidence=dict(touch=data))
        )
        db.flush()
        yield db, acct, plan, opening, data, command


def test_price_changes_must_follow_last_verified_amendment(entry):
    db, acct, plan, opening, data, command = entry
    part = data["parts"][0]
    live = acct.snapshot["orders"][0]
    live["open_price"] = "1.10100"
    assert touch.progress(db, acct, plan)["unknown"] == "0.10"
    assert touch.progress(db, acct, plan)["last_confirmed_at"] == 17
    part["modify"] = command("amended", "modify", live).id
    assert touch.facts(db, acct, plan, data)[0][0] == "pending"
    part["prior_modify"] = part["modify"]
    part["modify"] = command("failed", "modify", dict(live, open_price="1.102"), "rejected").id
    assert touch.facts(db, acct, plan, data)[0][0] == "pending"
    live["open_price"] = opening.result["order"]["open_price"]
    assert touch.facts(db, acct, plan, data)[0][0] == "unknown"
    live.update(open_price="1.10100", sl="1.10500")
    assert touch.facts(db, acct, plan, data)[0][0] == "unknown"


def test_partial_execution_does_not_release_unknown_balance_even_after_exit(entry):
    db, acct, plan, opening, data, command = entry
    order = acct.snapshot["orders"][0]
    order.update(status="position", order_type="sell", lots="0.04")
    positions.fill(db, opening, dict(order))
    pos = db.query(m.Position).one()
    progress = touch.progress(db, acct, plan)
    assert progress["triggered"] and progress["filled"] == progress["position"] == "0.04"
    assert progress["unknown"] == "0.06"
    assert coordination.pending_risk(db, acct, plan)
    acct.snapshot.update(orders=[], history=[dict(order, status="closed")])
    pos.status, pos.remaining_lots = "closed", "0"
    db.flush()
    assert not positions.finish_flat(db, acct, plan)
    assert touch.progress(db, acct, plan)["unknown"] == "0.06"
    acct.snapshot["history"].append(dict(opening.result["order"], status="cancelled", lots="0.06"))
    acct.snapshot["history_truncated"] = True
    assert coordination.pending_risk(db, acct, plan)
    acct.snapshot["history_truncated"] = False
    progress = touch.progress(db, acct, plan)
    assert progress["cancelled"] == "0.06" and progress["filled"] == "0.04"
    assert positions.finish_flat(db, acct, plan)


def test_partial_close_of_full_fill_keeps_original_execution_size(entry):
    db, acct, plan, opening, data, command = entry
    order = acct.snapshot["orders"][0]
    order.update(status="position", order_type="sell")
    assert coordination.pending_risk(db, acct, plan)
    positions.fill(db, opening, dict(order))
    pos = db.query(m.Position).one()
    pos.remaining_lots = order["lots"] = "0.04"
    db.flush()
    progress = touch.progress(db, acct, plan)
    assert progress["filled"] == "0.10" and progress["position"] == "0.04"
    assert not coordination.pending_risk(db, acct, plan)
    acct.snapshot["orders"] = []
    assert coordination.pending_risk(db, acct, plan)


def test_offline_roundtrip_requires_identity_and_balanced_exit_evidence(entry):
    db, acct, plan, opening, data, command = entry
    closed = dict(
        acct.snapshot["orders"].pop(), status="closed", order_type="sell", comment="other"
    )
    assert coordination.pending_risk(db, acct, plan)
    acct.snapshot["history"] = [closed]
    assert coordination.pending_risk(db, acct, plan)
    closed["comment"] = "MW:opening"
    progress = touch.progress(db, acct, plan)
    assert progress["triggered"] and progress["orders"][0]["status"] == "closed"
    assert Decimal(progress["position"]) == 0
    db.add(
        m.Event(
            account_id=acct.id,
            plan_id=plan.id,
            command_id=opening.id,
            kind="broker_ticket_closed",
            source_key="verified",
            payload=dict(order=closed),
        )
    )
    db.flush()
    acct.snapshot["history"] = []
    assert not coordination.pending_risk(db, acct, plan)
    assert touch.progress(db, acct, plan)["filled"] == "0.10"
    acct.snapshot["orders"] = [
        dict(opening.result["order"], comment="other", open_time="different")
    ]
    assert coordination.pending_risk(db, acct, plan)


def test_replace_requires_positive_cancel_receipt(entry):
    db, acct, plan, opening, data, command = entry
    part = data["parts"][0]
    part["replace"] = True
    order = dict(acct.snapshot["orders"].pop(), status="cancelled")
    acct.snapshot["history"] = [order]
    assert touch.facts(db, acct, plan, data)[0][0] == "unknown"
    part["cancel"] = command("cancel", "cancel", order).id
    assert touch.facts(db, acct, plan, data)[0][0] == "unsent"


def test_previous_version_unresolved_execution_and_duplicate_part_stay_unsettled(entry):
    db, acct, plan, opening, data, command = entry
    acct.snapshot["orders"] = []
    opening.state = "expired"
    opening.generation = 1
    plan.approved_version = plan.version = 2
    db.add(
        m.Revision(
            account_id=acct.id,
            plan_id=plan.id,
            version=2,
            digest="b" * 64,
            spec={"steps": [{"id": "entry"}]},
        )
    )
    db.flush()
    assert coordination.pending_risk(db, acct, plan)
    opening.generation = None
    db.flush()
    assert not coordination.pending_risk(db, acct, plan)
    plan.approved_version = 1
    data["parts"].append(dict(data["parts"][0]))
    assert [row[0] for row in touch.facts(db, acct, plan, data)] == ["unknown", "unknown"]


def test_live_partial_fill_blocks_additions_only(entry):
    from alerts.capabilities.context import CapabilityError
    from alerts.trading import ticket_terms

    db, acct, plan, opening, data, command = entry
    order = acct.snapshot["orders"][0]
    order.update(status="position", order_type="sell", lots="0.04")
    positions.fill(db, opening, dict(order))
    db.get(m.ConditionState, (plan.id, 1, "entry")).evidence = {
        "touch": dict(data, worst_risk="20", target=dict(lots="0.10"))
    }
    db.flush()
    assert touch.reserved(db, acct) == Decimal("12")
    assert ticket_terms.reserved_slots(db, acct) == 1
    with pytest.raises(CapabilityError, match="部分成交"):
        touch.available_limit(db, acct, plan, {"action": "open"}, "50")
    assert touch.available_limit(db, acct, plan, {"action": "cancel"}, "50") == "50"


def test_actual_fee_and_verified_replacement():
    from types import SimpleNamespace as NS

    from alerts.trading.money import reserved_fee
    from alerts.trading.reconciliation import carry_fees

    source = dict(
        ticket="a",
        status="position",
        lots=".10",
        symbol="EURUSD",
        order_type="buy",
        open_price="1.1",
        broker_time="12",
    )
    acct = NS(
        identity=dict(currency="USD"), snapshot=dict(orders=[source], opening_fee_rates={"a": "20"})
    )
    assert Decimal(carry_fees(acct, dict(orders=[source], history=[]), [], {"a": "0"})["a"]) == 20
    rest = dict(source, ticket="b", lots=".06", commission="-2.4")
    cmd = NS(
        id="close",
        updated_at=1,
        payload=dict(action="close", ticket="a"),
        result=dict(broker_verified=True, closed_lots=".04", remaining_order=rest),
    )
    assert carry_fees(acct, dict(orders=[rest]), [cmd], {}) == {"b": "20"}
    assert reserved_fee(acct, rest, 0) == Decimal("2.4")
    assert not carry_fees(acct, dict(orders=[dict(rest, broker_time="other")]), [cmd], {})


def test_closed_unknown_balance_not_counted_as_live_risk(monkeypatch):
    from types import SimpleNamespace as NS

    from alerts.trading import domain, group_risk, touch_execution

    monkeypatch.setattr(domain, "blockers", lambda *_: [])

    def exposure(acct, tickets, at):
        assert tickets == {"live"}
        return Decimal("50"), Decimal("50")

    monkeypatch.setattr(group_risk, "exposure", exposure)
    rows = [
        ("pending", dict(ticket="live"), None),
        ("unknown", dict(ticket="closed", position_lots="0", unknown_lots=".06"), None),
    ]
    result = touch_execution._breach(
        NS(snapshot=dict(captured_at=1)),
        NS(max_account_risk_usd="40", group_budget_usd=None),
        NS(intent=NS(max_loss_usd="50")),
        rows,
        1,
    )
    assert result["reason"] == "ACCOUNT_RISK_LIMIT"
