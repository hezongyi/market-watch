"""Contract tests that do not require an MT4 terminal or a database."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from alerts.trading.market_inputs import HistoryPolicy, MarketInputs, market_inputs
from alerts.trading.pricing import price


def test_history_policy_is_selected_by_trusted_adapter_only():
    db = SimpleNamespace(
        info={"allow_gaps": True},
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
    )
    assert market_inputs(db).policy is HistoryPolicy.ACCOUNT
    db.info["oms_market"] = MarketInputs(object(), HistoryPolicy.ESTIMATE)
    with pytest.raises(RuntimeError, match="sandbox"):
        market_inputs(db)


@pytest.mark.parametrize("up,expected", [(True, "1.09761"), (False, "1.09760")])
def test_outward_tick(up, expected):
    assert price(Decimal("1.097605"), {"tick_size": "0.00001"}, up=up) == expected


def test_wire_command_requires_matching_dispatched_generation():
    from alerts.capabilities.context import CapabilityError
    from alerts.trading.broker_contract import command_frame

    acct = SimpleNamespace(id="isolated", generation=2, identity=dict(environment="demo"))
    cmd = SimpleNamespace(
        id="c",
        account_id=acct.id,
        request_id="r",
        generation=2,
        state="dispatched",
        expires_at=100,
        payload={"action": "cancel", "ticket": "1"},
    )
    assert command_frame(acct, cmd, 2, "100", None)["command_id"] == "c"
    for field, value in (
        ("account_id", "elsewhere"),
        ("generation", 1),
        ("state", "accepted"),
        ("state", "unknown"),
    ):
        invalid = SimpleNamespace(**{**vars(cmd), field: value})
        with pytest.raises(CapabilityError, match="not dispatched"):
            command_frame(acct, invalid, 2, "100", None)
    with pytest.raises(CapabilityError, match="superseded"):
        command_frame(acct, cmd, 1, "100", None)


def test_independent_entry_replay():
    from dataclasses import replace

    from alerts.trading.plan_engine import Decision, EntrySnapshot, Part, Target, evaluate

    target = Target(("0.01",) * 3, "1.09780", "1.10000", "1.09200")
    one = Part("pending", "0.01", "1.09780", "1.10000", "1.09200")
    empty = EntrySnapshot((), (), False, False)
    assert evaluate(empty).action == "price"
    assert evaluate(empty, target) == Decision("open", 0)
    entry = EntrySnapshot((one, one, Part("unsent")), target.amounts, False, False)
    assert evaluate(entry, target) == Decision("open", 2)
    assert evaluate(entry, replace(target, price="1.09779")) == Decision("modify", 0)
    assert evaluate(entry, replace(target, tp="1.09201")).action == "replace"
    assert evaluate(replace(entry, parts=(one,) * 3), target).action == "hold"
    for status, expected in (
        ("position", "manage"),
        ("closed", "manage"),
        ("active", "wait"),
        ("unknown", "block"),
        ("cancelled", "block"),
    ):
        facts = replace(entry, parts=(Part(status), one, Part("unsent")))
        assert evaluate(facts, target).action == expected
        assert evaluate(facts) == evaluate(facts, target)
    flat = replace(entry, parts=(Part("closed"), Part("cancelled"), Part("unsent")))
    assert evaluate(flat).action == "verify_flat"


@pytest.mark.parametrize("buy", [True, False])
def test_level_matches_ticket_specific_r_and_scope(buy):
    from alerts.trading.plan_engine import improves_stop, protection_levels
    from alerts.trading.position_watch import level_observation

    def terms(r):
        return dict(
            steps=[
                dict(
                    intent=dict(sl_policy="entry_break_even_v1", position_step="a"),
                    condition=dict(kind="at_or_above", source="mt4_r_v1", threshold=r),
                )
            ]
        )

    base, scope = terms("1"), dict(terms("2"), positions={"a": "A"})
    for pid, entry, expected in [
        ("A", "100", "104" if buy else "96"),
        ("B", "101", "103" if buy else "99"),
        (None, "101", "103" if buy else "99"),
    ]:
        order = dict(
            order_type="buy" if buy else "sell",
            open_price=entry,
            sl=str(int(entry) + (-2 if buy else 2)),
        )
        assert list(protection_levels(base, scope, pid, order)) == [(buy, Decimal(expected))]
        condition = SimpleNamespace(**(scope if pid == "A" else base)["steps"][0]["condition"])
        quote = dict(observed_at=1, bid=expected if buy else "999", ask="0" if buy else expected)
        assert level_observation(order, quote, condition)
        quote["bid" if buy else "ask"] = entry
        assert not level_observation(order, quote, condition)
        assert improves_stop(buy, Decimal(order["sl"]), Decimal(entry))
        assert not improves_stop(buy, Decimal(expected), Decimal(entry))


def test_verified_exit_requires_positive_closure_evidence():
    from alerts.trading.plan_engine import closed_bar_hit, verified_flat

    done = ("closed", Decimal(0), False)
    assert verified_flat((done,))
    assert not verified_flat(())
    for bad in (
        ("open", Decimal(0), False),
        ("closed", Decimal(1), False),
        ("closed", Decimal(0), True),
    ):
        assert not verified_flat((done, bad))
    for direction in ("above", "below"):
        assert closed_bar_hit("close_" + direction, 1, 1)
        assert not closed_bar_hit("line_" + direction, 1, 1)


def test_engine_and_minute_dependencies():
    import ast
    from pathlib import Path

    from alerts.simulation import minute_model
    from alerts.trading import plan_engine

    tree = ast.parse(Path(plan_engine.__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not node.level and node.module in {"typing", "dataclasses", "decimal"}
        assert not isinstance(node, ast.Import)
    source = Path(minute_model.__file__).read_text()
    assert all(word not in source for word in ("workflow", "sl_policy", "m.Revision"))


def test_resume_requires_matching_cursor_and_gap_policy():
    from alerts.capabilities.context import CapabilityError
    from alerts.simulation.minute_model import MODEL
    from alerts.simulation.sessions import require_checkpoint

    terms = dict(symbol="EURUSD", balance=10000, model=MODEL, allow_gaps=True)
    view = dict(at=60000, playback=terms)
    checkpoint = dict(
        schema=1, at=60000, quotes={}, minutes="m", oms="o", broker="b", practice=terms
    )
    require_checkpoint(checkpoint, view, True)
    for field in checkpoint:
        with pytest.raises(CapabilityError, match=field):
            require_checkpoint({k: v for k, v in checkpoint.items() if k != field}, view, True)
    for field in terms:
        with pytest.raises(CapabilityError, match=field):
            require_checkpoint(
                dict(checkpoint, practice={k: v for k, v in terms.items() if k != field}),
                view,
                True,
            )
    with pytest.raises(CapabilityError, match="allow_gaps"):
        require_checkpoint(dict(checkpoint, practice=dict(terms, allow_gaps=False)), view, True)
    with pytest.raises(CapabilityError, match="at"):
        require_checkpoint(dict(checkpoint, at=120000), view, True)
    with pytest.raises(CapabilityError, match="practice"):
        require_checkpoint(checkpoint, view, False)
