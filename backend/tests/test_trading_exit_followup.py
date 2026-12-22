"""Public plan lifecycle and broker outcomes for unified exits."""
from decimal import Decimal

import pytest
from alerts.trading import bridge, management, service
from alerts.trading import models as m
from alerts.trading import schemas as s
from alerts.trading.domain import order_hash
from sqlalchemy import select
from test_trading_commands import snapshot
from test_trading_handoff import prepare
from test_trading_managed_exit import action, position
from test_trading_management import roundtrip
from test_trading_revisions import quote, spec

from adapters.mt4.agent.mock import MockTerminal

pytest_plugins = ("test_trading_commands",)


def scope_spec(orders, existing):
    external = {
        key: dict(ticket=order["ticket"], symbol=order["symbol"], expected_order_hash=order_hash(order),
                  lots_basis="adoption", risk_basis="adoption")
        for key, order in orders.items() if key not in existing
    }
    definition = dict(symbol="EURUSD", side="sell", hours=24, rules=[
        dict(group=True, group_key="flat", unit="below", action="all", value="1.04000")
    ])
    step = dict(id="flat", module="exit", trigger="a", targets=list(orders), exit_scope="selected_positions",
                condition=dict(kind="at_or_below", source="mt4_exit_v1", threshold="1.04000"),
                intent=action("a", action="close", close_remaining=True))
    return dict(spec(), schema_version=2, management_rules=definition, external=external, positions=existing,
                steps=[step] if orders else [])


@pytest.mark.parametrize("sequential", [False, True])
def test_join_then_exit_once_on_rebound(database, account_id, tmp_path, sequential):
    orders = {"a":position("10", "0.30"), "b":position("20", "0.40")}
    initial = dict(snapshot().model_dump(), orders=list(orders.values()))
    with database.begin() as db:
        acct = service.account(db, account_id)
        acct.snapshot = initial
        draft = service.save_plan(db, acct, s.SavePlan(account_id=acct.id, expected_version=0,
            idempotency_key="empty", spec=scope_spec({}, {})))
        pid = draft["id"]
        existing = {}
        if sequential:
            first = prepare(db, acct, scope_spec({"a":orders["a"]}, {}), pid=pid, version=1)
            result = service.apply_plan(db, acct, first)
            existing["a"] = result["managed_positions"][0]["position_id"]
        request = prepare(db, acct, scope_spec(orders, existing), pid=pid, version=2 if sequential else 1)
        review = service.preview(db, acct, db.get(m.Plan, pid))
        change = review["steps"][0]["scope_change"]
        assert change["previous_count"] == int(sequential)
        assert Decimal(change["previous_lots"]) == (Decimal("0.30") if sequential else 0)
        assert change["count"] == 2 and Decimal(change["lots"]) == Decimal("0.70")
        result = service.idempotent(db, acct, request, service.apply_plan)
        assert result == service.idempotent(db, acct, request, service.apply_plan)
        assert len(result["rules"]) == 1
        assert "平清 2 笔，共 0.70 手" in result["watch"]["next"]
        quote(acct, "1.04000")
        management.tick(db, acct)
    terminal = MockTerminal(tmp_path / "demo.db", initial)
    first, _ = roundtrip(database, account_id, terminal)
    with database.begin() as db:
        acct = service.account(db, account_id)
        quote(acct, "1.04030")
        management.tick(db, acct)
    second, _ = roundtrip(database, account_id, terminal)
    assert {item["payload"]["ticket"] for item in (first, second)} == {"10", "20"}
    assert not terminal.snapshot()["orders"]
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
        assert len(list(db.scalars(select(m.Command)))) == 2
    terminal.close()
