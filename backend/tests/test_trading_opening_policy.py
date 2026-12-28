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
        tradable=[True] * len(rows),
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
    for altered in [tape([-1, 26]), tape([-1, 26, -1])]:
        assert engine.replay(p, state, altered, START + 51, SPREAD)["terminal"] == "review"
    assert engine.replay(p, {}, t, START + 51, SPREAD, START)["terminal"] == "review"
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


def opening_ready(
    database, account_id, monkeypatch, prices, *, competing=False, recovery=False, cutoff=False, dynamic=False
):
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
        lambda *a, **kw: dict(
            status="closed",
            start=at + 1000 if recovery else start,
            close=at - 3600000,
            **({"clock": "first_recovery_v1"} if recovery else {}),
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
    if dynamic:
        from alerts.trading import candle_stop
        from test_trading_candle_initial import POLICY
        entry=body["steps"][0]
        entry["initial_stop_v1"]=dict(POLICY,shift=1)
        entry["intent"].pop("sl")
        entry["intent"]["entry_policy"]="candle_initial_v1"
        source=s.MarketBinding(composite_id="source",revision_id="rev",calendar="ny17",history_version_id="hist",mapping_id="m")
        monkeypatch.setattr(candle_stop,"binding",lambda *a,**kw:source)
        monkeypatch.setattr(candle_stop,"resolve",lambda *args,**kw:dict(sl="1.07200",high="1.07140",low="1.06600",start=1,end=2,as_of=now_ms()))
    with database.begin() as db:
        acct = service.account(db, account_id)
        role = db.get(Preference, runtime_health.key("trading_management"))
        role.value = {
            **role.value,
            "watermark": {"workflow": 8 if dynamic else 7 if cutoff else 6 if recovery else 5},
        }
        if recovery:
            from alerts.trading import opening_clock

            monkeypatch.setattr(
                opening_clock,
                "schedule",
                lambda *args, **kwargs: dict(trade=True, quote=True, next_boundary=start + 400000),
            )
            session = dict(
                observed_at=at, states={"EURUSD": dict(phase="closed", next_boundary=start)}
            )
            acct.snapshot = {
                **acct.snapshot,
                "broker_sessions": session,
                "opening_agent_v2": True,
                "opening_tapes": {"EURUSD": {**tape([]), "since": at}},
            }
        for n in range(2 if competing else 1):
            if n:
                body["entry_deadline"] = start + 120000
            q = s.SavePlan(
                account_id=account_id,
                expected_version=0,
                idempotency_key=f"weekend-{n}",
                spec=body,
                opening_choice=dict(
                    COMBO,
                    clock="first_recovery_v1",
                    dispatch_until=start + 70000 if cutoff else None,
                )
                if recovery
                else COMBO,
            )
            draft = service.save_plan(db, acct, q)
            plan = db.get(m.Plan, draft["id"])
            check = entry_preparation.review(db, acct, plan)
            assert not check["issues"], check["steps"]
            assert len(check["opening_estimates"]) == 3
            if dynamic:
                assert all(r["sl"] == "1.07200" and r["lots"] and r["worst_risk"] and r["rr"]
                           for r in check["opening_estimates"])
            approved = entry_preparation.approve(
                db,
                acct,
                s.ApprovePlan(
                    account_id=acct.id,
                    plan_id=plan.id,
                    version=1,
                    digest=draft["digest"],
                    idempotency_key=f"approve-{n}",
                ),
            )
            start_deferred(db, acct, approved)
        management.tick(db, acct)
        assert not db.scalar(select(m.Command))
        for mod in [bridge, management, service, entry_preparation]:
            monkeypatch.setattr(mod, "now_ms", lambda: start + 10)
        t = tape(prices[:2])
        t["since"] = at
        for item in t["ticks"]:
            item[0] += start - START
        last, bid, ask = t["ticks"][-1]
        acct.snapshot = {
            **acct.snapshot,
            **(
                {
                    "broker_sessions": dict(
                        observed_at=last,
                        symbols={"EURUSD": {}},
                        states={
                            "EURUSD": dict(
                                trade=True, quote=True, phase="open", next_boundary=start + 400000
                            )
                        },
                    )
                }
                if recovery
                else {}
            ),
            "opening_agent_v2": True,
            "opening_tapes": {"EURUSD": t},
            "quotes": {"EURUSD": dict(bid=bid, ask=ask, observed_at=last, broker_time="native")},
            "captured_at": last,
        }
        acct.observed_at = last
        return plan.id, at, start, t


@pytest.mark.parametrize(
    "prices,expected",
    [
        ([-20, -15], "sell_stop"),
        ([4, 5], "sell"),
        ([14, 15], "sell_limit"),
        ([-20, -15, 14, 15], "sell_limit"),
        ([-20, -15, 4, 5], "sell"),
        ([26, 27], "expired"),
    ],
)
@pytest.mark.parametrize("recovery,dynamic", [(False,False),(True,False),(True,True)])
def test_approved_opening_dispatch(
    database, account_id, monkeypatch, prices, expected, tmp_path, recovery,dynamic
):
    pid, at, start, t = opening_ready(database, account_id, monkeypatch, prices, recovery=recovery,dynamic=dynamic)
    with database.begin() as db:
        acct = service.account(db, account_id)
        plan = db.get(m.Plan, pid)
        management.tick(db, acct)
        if expected == "expired":
            assert plan.state == "expired" and not db.scalar(select(m.Command))
            return
        cmd = db.scalar(select(m.Command))
        assert cmd, [(e.kind, e.payload) for e in db.scalars(select(m.Event))]
        if len(prices) > 2:
            assert cmd.payload["order_type"] == "sell_stop"
            t = tape(prices)
            t["since"] = at
            for item in t["ticks"]:
                item[0] += start - START
            last, bid, ask = t["ticks"][-1]
            acct.snapshot = {
                **acct.snapshot,
                "opening_tapes": {"EURUSD": t},
                "captured_at": last,
                "quotes": {
                    "EURUSD": dict(bid=bid, ask=ask, observed_at=last, broker_time="native")
                },
            }
            acct.observed_at = last
            db.flush()
            db.expire_all()
        frame = bridge.dispatch(db, acct, acct.generation)
        assert frame, cmd.result
        if frame["command_id"] != cmd.id:
            assert cmd.generation is None and cmd.state == "expired"
            assert cmd.result["reason"] == "SUPERSEDED_BEFORE_DISPATCH"
            previous = cmd
            cmd = db.get(m.Command, frame["command_id"])
            assert cmd.request_id == "reprice:" + previous.id
        assert frame["payload"]["order_type"] == expected
        assert frame["opening_guard"]["cursor"] == len(prices)
        if recovery:
            p = db.get(m.Revision, (pid, 1)).spec["opening_policy_v3"]
            assert "window" not in p and "start" not in p and p["expected"] < start
            facts = entry_preparation.prepared(db, plan).value["opening"]
            assert facts["start"] == start and facts["window"] == start + 300000
            if expected == "sell_limit":
                assert frame["payload"]["pending_until"] == start + 400000
        assert not bridge.dispatch(db, acct, acct.generation)

        if expected != "sell_limit":
            return
        from test_trading_commands import snapshot

        from adapters.mt4.agent.mock import MockTerminal

        terminal = MockTerminal(tmp_path / "opening.db", snapshot().model_dump())
        try:
            receipt = s.Receipt.model_validate(terminal.execute(frame))
            bridge.receipt(db, acct, 1, receipt)
            bridge.receipt(db, acct, 1, receipt)
            assert cmd.state == "succeeded", cmd.result
            snap = terminal.snapshot()
        finally:
            terminal.close()

        def publish():
            snap.update(
                sequence=acct.sequence + 1,
                captured_at=start + 10,
                opening_agent_v2=True,
                opening_tapes={"EURUSD": t},
                quotes=acct.snapshot["quotes"],
            )
            session = acct.snapshot.get("broker_sessions")
            bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))
            if recovery:
                # MockTerminal has no native broker session file.
                acct.snapshot = {**acct.snapshot, "broker_sessions": session}
            db.flush()

        publish()
        management.tick(db, acct)
        view = service.plan_view(db, plan)
        assert view["watch"]["expires_at"] == frame["payload"]["pending_until"]
        assert "等待回踩成交" in view["watch"]["next"]
        assert "Sell Limit" in view["watch"]["next"]
        t["ticks"].append([start + 5, "1.06440", "1.06450"])
        t["tradable"].append(True)
        t["sequence"] += 1
        publish()
        management.tick(db, acct)
        cancel = bridge.dispatch(db, acct, 1)
        assert cancel and cancel["payload"]["action"] == "cancel"
        rejection = s.Receipt(
            command_id=cancel["command_id"],
            state="rejected",
            evidence={"reason": "ticket already filled"},
        )
        bridge.receipt(db, acct, 1, rejection)
        bridge.receipt(db, acct, 1, rejection)
        snap["orders"][0].update(status="position", order_type="sell", open_price="1.06600")
        publish()
        management.tick(db, acct)
        pos = db.scalar(select(m.Position))
        assert pos and pos.ticket == cmd.id
        from alerts.trading.revisions import r_level

        tightened = dict(pos.anchor, risk_sl=pos.anchor["sl"], sl=pos.anchor["open_price"])
        assert r_level(tightened, 1) == D("1.06000")
        assert r_level(tightened, 2) == D("1.05400")
        assert D(pos.anchor["open_price"]) == D("1.066")
        assert D(pos.anchor.get("risk_sl", pos.anchor["sl"])) - D(pos.anchor["open_price"]) == D(
            ".006"
        )
        opens = [c for c in db.scalars(select(m.Command)) if c.payload["action"] == "open"]
        assert [c.id for c in opens if c.generation is not None] == [frame["command_id"]]
        assert all(c.state == "expired" and c.result["reason"] == "SUPERSEDED_BEFORE_DISPATCH"
                   for c in opens if c.generation is None)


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
    from alerts.calendar_profile import Closure

    holiday = Closure(
        reason="fixture",
        source="https://example.org/synthetic",
        start=datetime.fromisoformat("2026-12-24T19:00+00:00"),
        end=datetime.fromisoformat("2026-12-27T23:00+00:00"),
    )
    assert policy.interval(calendar, (holiday,), ms("2026-12-25T12:00")) == (
        ms("2026-12-24T19:00"),
        ms("2026-12-27T23:00"),
        ms("2026-12-28T22:00"),
    )
    assert policy.interval(calendar, (), ms("2027-01-02T12:00")) is None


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


@pytest.mark.parametrize("direction", [-1, 1])
def test_sources_must_agree_at_each_transition(direction):
    tick = D("0.00001")
    for choice, stop in (
        (COMBO, True),
        (dict(strategy="improve", distance="0.2"), False),
        (dict(strategy="retest", maximum="0.5"), True),
    ):
        p, _ = sample(direction, choice, stop)
        for name in ("price", "limit", "boundary", "retest"):
            if not p.get(name):
                continue
            level = D(p[name])
            assert engine.same_partition(p, level, level)
            assert not engine.same_partition(p, level - tick, level + tick)
            assert not engine.same_partition(p, level, level + tick)
            assert engine.same_partition(p, level + tick, level + 2 * tick)


@pytest.mark.parametrize(
    "prices,changes,violation",
    [
        ([14, 15], {}, None),
        ([14, 15], {"open_price": "1.06599"}, "opening_price_outside_approved_limit"),
        ([14, 15], {"sl": "0"}, "initial_protection_missing"),
        ([14, 15], {"lots": "0.01"}, "opening_quantity_or_direction_changed"),
        ([-5, -4], {"open_price": "1.06000"}, "filled_risk_outside_approved_limit"),
    ],
)
def test_fast_pending_fill(database, account_id, monkeypatch, tmp_path, prices, changes, violation):
    from test_trading_commands import snapshot

    from adapters.mt4.agent.mock import MockTerminal

    opening_ready(database, account_id, monkeypatch, prices)
    with database.begin() as db:
        acct = service.account(db, account_id)
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, 1)
        terminal = MockTerminal(tmp_path / "fast.db", snapshot().model_dump())
        try:
            raw = terminal.execute(frame)
        finally:
            terminal.close()
        raw["evidence"]["order"].update(status="position", order_type="sell", **changes)
        receipt = s.Receipt.model_validate(raw)
        bridge.receipt(db, acct, 1, receipt)
        cmd = db.get(m.Command, frame["command_id"])
        if violation:
            assert cmd.state == "unknown"
            assert violation in cmd.result["protection_violations"]
        else:
            assert cmd.state == "succeeded", cmd.result
        management.tick(db, acct)
        assert not bridge.dispatch(db, acct, 1)
        assert len(list(db.scalars(select(m.Command)))) == 1


def test_earlier_cutoff_fences_old_executor(database, account_id, monkeypatch):
    from alerts.trading import workflow_actions as workflow

    pid, _, start, _ = opening_ready(
        database, account_id, monkeypatch, [14, 15], recovery=True, cutoff=True
    )
    with database.begin() as db:
        rev = db.get(m.Revision, (pid, 1))
        assert rev.spec["opening_policy_v3"]["deadline"] == start + 70000
        assert rev.spec["entry_deadline"] > start + 70000
        assert db.get(Preference, workflow.MINIMUM_FORMAT_KEY).value["minimum"] == 7
        monkeypatch.setattr(workflow, "WORKFLOW_FORMAT", 6)
        with pytest.raises(RuntimeError, match="Unsupported"):
            workflow.check_execution_format(db)
        monkeypatch.setattr(workflow, "WORKFLOW_FORMAT", 7)
        workflow.check_execution_format(db)
        acct = service.account(db, account_id)
        management.tick(db, acct)
        frame = bridge.dispatch(db, acct, acct.generation)
        assert frame["payload"]["pending_until"] == start + 70000
        assert bridge.dispatch(db, acct, acct.generation) is None


def test_observation_comparison_does_not_invent_fills():
    from scripts.acceptance.oms_opening_compare import compare

    rows = []
    for choice in [
        dict(strategy="original_only"),
        dict(strategy="chase", distance="0.2"),
        dict(strategy="retest", maximum="0.5"),
        COMBO,
    ]:
        p, _ = sample(choice=choice)
        p.update(expected=START - 50000, deadline=START + 400000, symbol="EURUSD")
        for prices in ([-1, -1], [5, 5], [15, 15], [26, 26]):
            rows.append(
                dict(
                    policy=p,
                    tape=tape(prices),
                    start=START,
                    confirmed_at=START + 1,
                    captured_at=START + 2,
                    verified=True,
                    max_spread=str(SPREAD),
                    session_end=START + 500000,
                )
            )
    report = compare([*rows, {"policy": p}])["EURUSD"]
    assert report["verified"] == 16 and report["missing_rate"] == 1 / 17
    assert report["price_paths"] == {
        "original": 4,
        "market": 2,
        "retest": 3,
        "OPENING_TOUCHED": 3,
        "OPENING_BEYOND_LIMIT": 4,
    }
    first = report["samples"][0]
    assert first["fixed"]["window"] == START + 250000
    assert first["recovery"]["window"] == START + 300000
    assert "risk_delta" not in first and "duplicate_dispatches" not in first
