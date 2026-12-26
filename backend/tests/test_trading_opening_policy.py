# ruff: noqa: F811
"""Opening-policy replay on isolated accounts; never contacts a broker."""

from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from alerts import runtime_health
from alerts.capabilities.context import CapabilityError
from alerts.storage import Preference, now_ms
from alerts.trading import bridge, entry_preparation, management, market_basis, service
from alerts.trading import models as m
from alerts.trading import opening_execution as engine
from alerts.trading import opening_policy as policy
from alerts.trading import schemas as s
from pydantic import ValidationError
from sqlalchemy import select
from test_trading_entry_modes import account_id, pending_spec, start_deferred  # noqa: F401

COMBO = dict(strategy="chase", distance="0.2", overflow="retest", maximum="0.5")
START = 100000
SPREAD = D("0.00030")


def sample(side=-1, choice=COMBO, stop=True):
    order = SimpleNamespace(
        price="1.06700",
        sl=str(D("1.06700") - side * D(".005")),
        tp=None,
        max_deviation="0.00020",
        order_type=("buy" if side == 1 else "sell") + ("_stop" if stop else "_limit"),
    )
    return {
        **policy.freeze(s.OpeningChoice(**choice), order, D(".00001"), D(".005")),
        "start": START,
        "window": START + 300000,
    }, order


def tape(prices, side=-1, offset=0):
    rows = []
    for i, x in enumerate(prices):
        q = D("1.06700") + side * D(x) * D(".0001")
        rows.append(
            [
                START + i + offset,
                str(q if side < 0 else q - D(".0001")),
                str(q if side > 0 else q + D(".0001")),
            ]
        )
    return dict(
        epoch="mock",
        since=START - 10000,
        sequence=len(rows) + offset,
        ticks=rows,
        bounded_market=True,
    )


@pytest.mark.parametrize("side", [-1, 1])
@pytest.mark.parametrize(
    "prices,result",
    [
        ([-40, -10], "original"),
        ([-3, -1, 2], "market"),
        ([0, 0], "market"),
        ([5, 5], "market"),
        ([10, 10], "wait"),
        (["10.1", 15], "retest"),
        ([25, 25], "retest"),
        (["25.1", 5], "OPENING_BEYOND_LIMIT"),
        ([15, 10], "OPENING_RETURNED"),
        ([-52, -52], "OPENING_INVALID"),
        ([2, -1], "OPENING_RETURNED"),
    ],
)
def test_stop_paths(side, prices, result):
    p, order = sample(side)
    t = tape(prices, side)
    state = engine.replay(p, {}, t, START + 1000, SPREAD)
    if state.get("terminal"):
        assert state["reason"] == result
        return
    assert state.get("branch", "original") == ("market" if result == "wait" else result)
    q = D(t["ticks"][-1][2 if side > 0 else 1])
    if result == "wait":
        with pytest.raises(CapabilityError):
            engine.reprice(p, state, order, q)
        return
    term = engine.reprice(p, state, order, q)
    if result == "market":
        assert side * (q - D(p["price"])) + D(term["max_deviation"]) <= D(p["a"])
    if result == "retest":
        assert term["order_type"].endswith("_limit")
        assert D(term["price"]) == D(order.price) + side * D(".001")
        assert abs(D(term["price"]) - D(order.sl)) == D(".006")


@pytest.mark.parametrize("side", [-1, 1])
def test_improvement_and_retest(side):
    p, order = sample(side, {"strategy": "improve", "distance": "0.2"}, False)
    for x in [1, 10, 11]:
        t = tape([-x, -x], side)
        state = engine.replay(p, {}, t, START + 1000, SPREAD)
        if x > 10:
            assert state["terminal"] == "skip"
        else:
            q = D(t["ticks"][-1][2 if side > 0 else 1])
            term = engine.reprice(p, state, order, q)
            assert D(term["max_deviation"]) <= x * D(".0001")
    p, order = sample(side, {"strategy": "retest", "maximum": "0.5"})
    assert p["retest"] == p["price"]
    assert engine.replay(p, {}, tape([0, 0], side), START + 1, SPREAD)["branch"] == "wait"
    assert engine.replay(p, {}, tape([0, 2], side), START + 1, SPREAD)["branch"] == "retest"


def test_ordering_and_window():
    p, _ = sample()
    t = tape([-1, -1])
    state = engine.replay(p, {}, t, START + 50, SPREAD)
    assert engine.replay(p, state, t, START + 51, SPREAD) == state
    assert engine.replay(p, state, t, p["window"], SPREAD)["terminal"] == "review"
    full = tape([-1, -1], offset=2)
    full["ticks"][-1][0] = p["window"] - 1
    waiting = engine.replay(p, state, full, p["window"], SPREAD, p["window"] - 1)
    assert not waiting.get("terminal") and not waiting.get("ordinary")
    assert (
        engine.replay(p, waiting, full, p["window"] + 2500, SPREAD, p["window"] - 1)["terminal"]
        == "review"
    )
    assert engine.replay(p, waiting, full, p["window"] + 500, SPREAD, p["window"])["ordinary"]
    for bad in (dict(t, epoch="restart"), dict(t, sequence=10), dict(t, since=START)):
        assert engine.replay(p, state, bad, START + 60, SPREAD)["terminal"] == "review"
    state = engine.replay(p, state, tape([3, 5], offset=2), START + 70, SPREAD)
    assert state["branch"] == "market"
    end = tape([3, 5], offset=4)
    end["ticks"][-1][0] = p["window"] - 1
    assert (
        engine.replay(p, state, end, p["window"], SPREAD, p["window"])["reason"]
        == "OPENING_TIMEOUT"
    )
    assert engine.replay(p, {}, None, p["window"], SPREAD)["terminal"] == "review"


@pytest.mark.parametrize(
    "bad",
    [
        dict(strategy="chase"),
        dict(strategy="original_only", distance="0.2"),
        dict(strategy="improve", distance="0.2", overflow="retest", maximum="0.5"),
        dict(strategy="chase", distance="0.2", unit="ATR"),
        dict(strategy="retest", maximum="-1"),
        dict(strategy="chase", distance="0.2", unapproved=True),
    ],
)
def test_bad_choice(bad):
    with pytest.raises(ValidationError):
        s.OpeningChoice(**bad)


def test_rounded_thresholds():
    with pytest.raises(CapabilityError):
        sample(choice=dict(COMBO, maximum="0.2001"))
    with pytest.raises(CapabilityError):
        sample(choice=dict(COMBO, distance="0.000001"))


@pytest.mark.parametrize(
    "prices,expected",
    [
        ([-20, -15], "sell_stop"),
        ([4, 5], "sell"),
        ([14, 15], "sell_limit"),
        ([26, 27], "expired"),
    ],
)
def test_approved_opening_dispatch(database, account_id, monkeypatch, prices, expected):
    at = now_ms()
    start = at + 10000
    ref = dict(source="mt4", bid="1.07000", ask="1.07010", at=at - 3600000)
    src = dict(
        revision_id="rev",
        history_version_id="hist",
        composite_id="source",
        mapping_id="m",
        calendar_digest="cal",
    )
    monkeypatch.setattr(
        policy,
        "context",
        lambda *a: dict(
            status="closed",
            start=start,
            end=start + 1000000,
            reference=ref,
            source=src,
            reason=None,
            market=True,
            pip="0.0001",
        ),
    )
    monkeypatch.setattr("alerts.history_retention.lock_reference_values", lambda *a, **kw: None)
    monkeypatch.setattr(
        engine, "binding", lambda *a: (SimpleNamespace(id="rev"), None, None, "cal")
    )
    monkeypatch.setattr(
        market_basis, "reference_quote", lambda db, acct, *a: acct.snapshot["quotes"]["EURUSD"]
    )
    body = pending_spec(deadline_offset=500000, expires_offset=600000)
    body["steps"][0]["intent"].update(
        order_type="sell_stop", price="1.06700", sl="1.07200", tp="1.05000"
    )
    with database.begin() as db:
        acct = service.account(db, account_id)
        role = db.get(Preference, runtime_health.key("trading_management"))
        role.value = {**role.value, "watermark": {"workflow": 5}}
        q = s.SavePlan(
            account_id=account_id,
            expected_version=0,
            idempotency_key="weekend",
            spec=body,
            opening_choice=COMBO,
        )
        draft = service.save_plan(db, acct, q)
        plan = db.get(m.Plan, draft["id"])
        check = entry_preparation.review(db, acct, plan)
        assert not check["issues"], check["steps"]
        assert len(check["opening_estimates"]) == 3
        approved = entry_preparation.approve(
            db,
            acct,
            s.ApprovePlan(
                account_id=acct.id,
                plan_id=plan.id,
                version=1,
                digest=draft["digest"],
                idempotency_key="approve",
            ),
        )
        start_deferred(db, acct, approved)
        management.tick(db, acct)
        assert not db.scalar(select(m.Command))
        for mod in [bridge, management, service, entry_preparation]:
            monkeypatch.setattr(mod, "now_ms", lambda: start + 10)
        t = tape(prices)
        t["since"] = at
        for item in t["ticks"]:
            item[0] += start - START
        last, bid, ask = t["ticks"][-1]
        acct.snapshot = {
            **acct.snapshot,
            "opening_agent_v2": True,
            "opening_tapes": {"EURUSD": t},
            "quotes": {"EURUSD": dict(bid=bid, ask=ask, observed_at=last, broker_time="native")},
            "captured_at": last,
        }
        acct.observed_at = last
        management.tick(db, acct)
        if expected == "expired":
            assert plan.state == "expired" and not db.scalar(select(m.Command))
            return
        cmd = db.scalar(select(m.Command))
        assert cmd, [(e.kind, e.payload) for e in db.scalars(select(m.Event))]
        frame = bridge.dispatch(db, acct, acct.generation)
        assert frame, cmd.result
        assert frame["payload"]["order_type"] == expected
        assert frame["opening_guard"]["cursor"] == 2
        assert not bridge.dispatch(db, acct, acct.generation)


def test_calendar_weekend_and_dst():
    from datetime import datetime

    from alerts.domain import calendar_from

    calendar = calendar_from(
        "ny17",
        dict(
            revision="test",
            source_session=dict(
                source="mt4",
                channel="dukascopy",
                environment="demo",
                provider_symbol="EURUSD",
                account_scope="public",
                timezone="America/New_York",
                reviewed_start="2026-01-01T00:00Z",
                reviewed_end="2027-01-01T00:00Z",
                evidence_url="https://example.org",
                applicability="test",
                weekly_closures=[dict(start=6780, end=9660)],
            ),
        ),
    )

    def ms(s):
        return int(datetime.fromisoformat(s + "+00:00").timestamp() * 1000)

    assert policy.interval(calendar, (), ms("2026-03-07T10:00")) == (
        ms("2026-03-06T22:00"),
        ms("2026-03-08T21:00"),
        ms("2026-03-09T21:00"),
    )
    assert policy.interval(calendar, (), ms("2026-03-09T10:00")) is None


def test_wide_spread_waits_and_does_not_erase_boundary():
    p, _ = sample()
    first = tape([-20])
    first["ticks"][0][2] = "1.07000"
    state = engine.replay(p, {}, first, START, SPREAD)
    assert state["stable"] == 0 and not state.get("terminal")
    assert engine.replay(p, state, tape([-5, -4], offset=1), START + 3, SPREAD)["stable"] == 2
    crossed = tape([30])
    crossed["ticks"][0][2] = "1.06440"
    assert engine.replay(p, {}, crossed, START, SPREAD)["reason"] == "OPENING_BEYOND_LIMIT"


def test_retest_replays_between_snapshots(monkeypatch):
    p, _ = sample()
    p["symbol"] = "EURUSD"
    prep = SimpleNamespace(
        value={"opening_dispatch": dict(branch="retest", epoch="mock", cursor=2)}
    )
    acct = SimpleNamespace(snapshot={"opening_tapes": {"EURUSD": tape([15, 16, 26, 16])}})
    events = []
    monkeypatch.setattr(service, "event", lambda *a, **kw: events.append(a))
    for _ in range(2):
        engine.monitor_retest(
            None,
            acct,
            SimpleNamespace(id="a"),
            SimpleNamespace(opening_policy_v2=p),
            prep,
            SimpleNamespace(id="b", state="dispatched", result=None),
            START + 400000,
        )
    assert prep.value["retest_reason"] == "OPENING_INVALID" and len(events) == 1


def test_reference_only_cannot_grant_authority(monkeypatch):
    monkeypatch.setattr(policy, "selected", lambda *a, **kw: (object(), None))
    monkeypatch.setattr(policy, "binding", lambda *a: None)
    monkeypatch.setattr(policy, "last_bar", lambda *a: (None, {"close": "1.06780", "end": START}))
    data = policy.context(None, SimpleNamespace(snapshot={"quotes": {}}), "EURUSD", START + 10000)
    assert data["reference"] == dict(close="1.06780", source="close", at=START)
    assert data["status"] == "unknown" and not data.get("market")


def test_fill_boundaries():
    p = dict(direction=-1, sl="1.072", tp="1.060", choice={"min_rr": "1"})
    order = dict(order_type="sell_limit", price="1.066")
    assert not engine.fill_violation(p, order, "1.066")
    assert engine.fill_violation(p, order, "1.06599") == "opening_price_outside_approved_limit"
    assert engine.fill_violation(p, order, "1.072") == "opening_invalid_stop_direction"
    assert (
        engine.fill_violation(p, dict(order, order_type="sell_stop"), "1.065")
        == "opening_reward_below_minimum"
    )


def test_file_terminal_guard(tmp_path):
    import json

    from adapters.mt4.agent.files import FileTerminal, PreconditionChanged

    identity = dict(
        environment="demo", broker="mock", server="local", login="999", terminal_id="test"
    )
    terminal = FileTerminal(tmp_path, identity)
    snap = dict(
        identity=identity,
        orders=[],
        ticket_identity_v1=True,
        pending_fill_identity_v1=True,
        opening_tapes={"EURUSD": tape([3, 4])},
    )
    (tmp_path / "snapshot.json").write_text(json.dumps(snap))
    assert terminal.snapshot()["opening_agent_v2"]
    guard = dict(epoch="mock", cursor=2, branch="market", price="1.067", limit="1.066")
    frame = dict(
        identity=identity,
        command_id="test",
        intent_hash="digest",
        generation=1,
        expires_at=START + 300000,
        max_account_risk_usd="10",
        opening_guard=guard,
        payload=dict(
            action="open",
            symbol="EURUSD",
            order_type="sell",
            price="1.0666",
            lots="0.01",
            sl="1.072",
            max_spread=".0003",
            max_deviation=".0001",
            rule_version="1",
            max_loss_usd="10",
        ),
    )
    command = tmp_path / "command.tsv"
    for replacement in (dict(epoch="changed"), dict(cursor=3)):
        with pytest.raises(PreconditionChanged):
            terminal.execute(dict(frame, opening_guard={**guard, **replacement}))
        assert not command.exists()
    terminal.execute(frame)
    fields = command.read_text().strip().split("\t")
    assert len(fields) == 34 and fields[27:] == ["0", "mock", "2", "market", "1.067", "1.066", "0"]
    terminal.lock.close()


@pytest.mark.parametrize(
    "distance,maximum,minutes", [("0.15", "0.4", 3), ("0.2", "0.5", 5), ("0.25", "0.6", 7)]
)
def test_neighbouring_parameters(distance, maximum, minutes):
    p, _ = sample(choice=dict(COMBO, distance=distance, maximum=maximum))
    p["window"] = START + minutes * 60000
    for x, branch in [
        (D(distance) * 50 - 1, "market"),
        (D(distance) * 50 + 1, "retest"),
        (D(maximum) * 50 + 1, "skip"),
    ]:
        t = tape([x, x])
        state = engine.replay(p, {}, t, START + 10, SPREAD)
        assert state.get("terminal", state.get("branch")) == branch
        t["ticks"][1][0] = p["window"]
        state = engine.replay(p, {}, t, p["window"], SPREAD, p["window"])
        assert state.get("terminal") in {"skip", "review"}
