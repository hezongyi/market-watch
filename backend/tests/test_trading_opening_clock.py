"""Account-bound recovery. All quotes and broker states are synthetic."""

from types import SimpleNamespace

import pytest
from alerts.storage import Preference
from alerts.trading import (
    broker_sessions as sessions,
)
from alerts.trading import (
    opening_clock,
    opening_execution,
    opening_policy,
    session_exceptions,
)
from alerts.trading.schemas import OpeningTape
from pydantic import ValidationError
from test_trading_broker_sessions import DEMO, metadata, ms
from test_trading_opening_policy import SPREAD, sample

SAT = ms("2026-12-26T12:00")
E = ms("2026-12-27T22:00")
S = E + 7201000
CLOSE = ms("2026-12-25T22:00")
NAME = "EURUSD"


def publish(db, acct, at, ticks=(), *, flags=None, epoch="one", seq=None, symbol=NAME, raw=None):
    tape = dict(
        since=SAT - 2000,
        epoch=epoch,
        sequence=len(ticks) if seq is None else seq,
        bounded_market=True,
        ticks=list(ticks),
        tradable=flags if flags is not None else [True] * len(ticks),
    )
    t, b, a = ticks[-1] if ticks else (0, "1.07000", "1.07010")
    snap = dict(
        captured_at=at,
        broker_online=True,
        ea_online=True,
        opening_agent_v2=True,
        trading_allowed=False,
        opening_tapes={symbol: tape},
        instruments=[dict(symbol=symbol, trade_allowed=True)],
        quotes={symbol: dict(observed_at=t, bid=b, ask=a)},
        pending_expiry_receipt_v1=True,
        split_pending_expiry_v1=True,
        pending_expiry_v1=True,
    )
    sessions.sync(db, acct, snap, raw or metadata(at))
    acct.snapshot = snap
    acct.sequence += 1
    return tape


def weekend(db):
    acct = SimpleNamespace(identity=DEMO, id="demo", snapshot={}, sequence=0)
    publish(db, acct, SAT)
    p, _ = sample()
    del p["start"], p["window"]
    p.update(
        symbol=NAME,
        clock="first_recovery_v1",
        expected=E,
        closed_at=CLOSE,
        closure_id="one",
        deadline=S + 900000,
    )
    return acct, p, opening_clock.anchor(acct, p, SAT)


def test_regular_and_exception_windows(database):
    with database.begin() as db:
        acct, p, _ = weekend(db)
        assert sessions.native_window(acct, NAME, SAT, db) == (CLOSE, E, ms("2027-01-01T22:00"))
        db.add(Preference(key=session_exceptions.KEY, value=dict(windows=[[NAME, E, E + 7200000]])))
        db.flush()
        assert sessions.native_window(acct, NAME, SAT, db)[:2] == (CLOSE, S - 1000)
        publish(db, acct, E + 1)
        assert sessions.native_window(acct, NAME, E + 1, db)[:2] == (CLOSE, S - 1000)
        publish(db, acct, SAT, symbol="BTCUSD")
        assert sessions.native_window(acct, "BTCUSD", SAT, db) is None
        gold = ms("2026-12-28T22:10")
        publish(db, acct, gold, symbol="XAUUSD")
        assert sessions.native_window(acct, "XAUUSD", gold, db) == (
            ms("2026-12-28T22:00"),
            ms("2026-12-28T23:00"),
            ms("2026-12-29T22:00"),
        )


@pytest.mark.parametrize("short", [True, False])
def test_delayed_recovery_includes_first_quote_and_does_not_slide(database, short):
    with database.begin() as db:
        acct, p, state = weekend(db)
        if short:
            p["deadline"] = S + 70000
        publish(db, acct, E + 600000)
        assert "start" not in opening_clock.resolve(db, acct, p, state, SAT, E + 600000)
        ticks = [[S - 1000, "1.06900", "1.06910"], [S, "1.06449", "1.06459"]]
        for at in (S, S + 1000):
            publish(db, acct, at, ticks, flags=[False, True])
            state = opening_clock.resolve(db, acct, p, state, SAT, at)
            assert state["candidate"][0] == S and "start" not in state
        ticks.append([S + 2000, "1.06650", "1.06660"])
        tape = publish(db, acct, S + 2000, ticks, flags=[False, True, True])
        state = opening_clock.resolve(db, acct, p, state, SAT, S + 2000)
        assert state["start"] == S and state["confirmed_at"] == S + 2000
        assert state["window"] == min(p["deadline"], S + 300000)
        assert state["until"] == p["deadline"]
        replay = opening_execution.replay({**p, **state}, state, tape, S + 2000, SPREAD, S + 2000)
        assert replay["reason"] == "OPENING_BEYOND_LIMIT"
        acct.snapshot["trading_allowed"] = True
        assert opening_clock.resolve(db, acct, p, state, SAT, S + 3000)["start"] == S


@pytest.mark.parametrize("bad", ["epoch", "overflow", "missing", "halt", "overwrite"])
def test_unknown_path_cannot_reopen(database, bad):
    with database.begin() as db:
        acct, p, state = weekend(db)
        ticks = [[S, "1.06710", "1.06720"]]
        publish(db, acct, S, ticks)
        state = opening_clock.resolve(db, acct, p, state, SAT, S)
        ticks.append([S + 1000, "1.06660", "1.06670"])
        tape = publish(db, acct, S + 1000, ticks)
        if bad == "epoch":
            tape["epoch"] = "two"
        if bad == "overflow":
            tape["sequence"] = 999
        if bad == "missing":
            tape.pop("tradable")
        if bad == "halt":
            tape["tradable"][-1] = False
        if bad == "overwrite":
            ticks[0][1] = "1.06410"
        result = opening_clock.resolve(db, acct, p, state, SAT, S + 1000)
        assert result.get("terminal") == "review" and "start" not in result


def test_early_open_needs_updated_broker_hours(database):
    with database.begin() as db:
        acct, p, state = weekend(db)
        first = E - 300000
        ticks = [[first, "1.06710", "1.06720"]]
        publish(db, acct, first, ticks)
        state = opening_clock.resolve(db, acct, p, state, SAT, first)
        assert "start" not in state
        raw = metadata(first)
        for kind in ("quote", "trade"):
            raw["symbols"][NAME][kind]["rows"] = [
                [0, 86100, 86400],
                *raw["symbols"][NAME][kind]["rows"],
            ]
        for i in (1, 2):
            ticks.append([first + i * 1000, "1.06700", "1.06710"])
            publish(db, acct, first + i * 1000, ticks, raw=raw)
        result = opening_clock.resolve(db, acct, p, state, SAT, first + 2000)
        assert result["start"] == first and result["window"] == E


def test_native_context_without_holiday_api_or_profile(database, monkeypatch):
    with database.begin() as db:
        acct, _, _ = weekend(db)
        rev = SimpleNamespace(
            id="revision",
            mapping_id="mapping",
            composite_id="chart",
            history_version_id="h",
            rules=dict(aggregation_calendar="ny17"),
        )
        monkeypatch.setattr(opening_policy, "binding", lambda *_: (rev, None, (), "verified"))
        monkeypatch.setattr(
            "alerts.trading.workflow_actions.require_capability", lambda *a, **kw: None
        )
        acct.snapshot["last_verified_quotes"] = {
            NAME: dict(observed_at=CLOSE - 1000, bid="1.07000", ask="1.07010")
        }
        ctx = opening_policy.context(db, acct, NAME, SAT)
        assert (
            not ctx["reason"]
            and ctx["clock"] == "first_recovery_v1"
            and ctx["reference"]["at"] == CLOSE - 1000
        )
        acct.snapshot["opening_tapes"][NAME].pop("tradable")
        assert opening_policy.context(db, acct, NAME, SAT)["reason"]


def test_bad_tape_does_not_claim_coverage():
    with pytest.raises(ValidationError):
        OpeningTape(epoch="one", since=SAT, sequence=1, ticks=[[S, "1", "2"]], tradable=[])


@pytest.mark.parametrize(
    "reason",
    [
        "stopped",
        "shortened",
        "inactive",
        "exception",
        "missing",
        "absent_symbol",
        "waiting",
        "confirming",
    ],
)
def test_retest_is_cancelled_when_execution_session_is_lost(database, reason, monkeypatch):
    monkeypatch.setattr("alerts.trading.service.event", lambda *a, **k: None)
    with database.begin() as db:
        acct, p, _ = weekend(db)
        publish(db, acct, S, [[S, "1.06550", "1.06560"]])
        tape = publish(
            db, acct, S + 1000, [[S, "1.06550", "1.06560"], [S + 1000, "1.06560", "1.06570"]]
        )
        session = acct.snapshot["broker_sessions"]["states"][NAME]
        assert session["phase"] == "open"
        if reason in {"waiting", "confirming"}:
            session["phase"] = reason
        elif reason == "absent_symbol":
            session["phase"] = "waiting"
            del acct.snapshot["broker_sessions"]["symbols"][NAME]
        elif reason == "stopped":
            session["phase"] = "closed"
        elif reason == "shortened":
            session["next_boundary"] = S + 60000
        elif reason == "inactive":
            tape["tradable"][-1] = False
        elif reason == "exception":
            db.add(
                Preference(
                    key=session_exceptions.KEY, value=dict(windows=[[NAME, S + 60000, S + 600000]])
                )
            )
            db.flush()
        else:
            acct.snapshot.pop("broker_sessions")
        prep = SimpleNamespace(
            value={
                "opening_dispatch": {"branch": "retest", "cursor": 1, "epoch": "one"},
                "opening": {"start": S},
            }
        )
        cmd = SimpleNamespace(
            id="cmd", state="dispatched", payload={"pending_until": S + 300000}, result={}
        )
        opening_execution.monitor_retest(
            db,
            acct,
            SimpleNamespace(id="p"),
            SimpleNamespace(opening_policy_v3=p),
            prep,
            cmd,
            S + 1000,
        )
        if reason in {"waiting", "confirming"}:
            assert "retest_cancel" not in prep.value
        else:
            assert prep.value["retest_cancel"] == S + 1000


def test_mt4_closed_refusal_blocks_only_new_risk_in_affected_symbol(database):
    from alerts.capabilities.context import CapabilityError
    from alerts.trading import bridge, models, schemas, service
    from alerts.trading.domain import check_intent
    from test_trading_commands import approved, intent, snapshot

    snap = snapshot()
    with database.begin() as db:
        acct = models.Account(
            identity=snap.identity.model_dump(),
            token_hash="test",
            enabled=True,
            snapshot=snap.model_dump(),
            observed_at=snap.captured_at,
            generation=1,
            sequence=1,
        )
        db.add(acct)
        db.flush()
        service.submit_command(db, acct, approved(db, acct))
        frame = bridge.dispatch(db, acct, acct.generation)
        assert frame
        bridge.receipt(
            db,
            acct,
            acct.generation,
            schemas.Receipt(
                command_id=frame["command_id"],
                state="rejected",
                evidence={"reason": "MT4 error 132"},
            ),
        )
        with pytest.raises(CapabilityError) as e:
            check_intent(acct, intent(), snap.captured_at, risk_limit="200")
        assert e.value.code == "MARKET_CLOSED"
        assert set(acct.snapshot["broker_halts"]) == {NAME}
        initial = acct.snapshot["broker_halts"][NAME]["at"]
        for phase, blocked in [
            ("open", True),
            ("closed", True),
            ("confirming", True),
            ("open", False),
        ]:
            fresh = snap.model_dump()
            fresh["captured_at"] = initial + 2000
            fresh["broker_sessions"] = {"states": {NAME: dict(phase=phase, stamp=initial + 1000)}}
            sessions.carry_halts(acct, fresh)
            assert bool(fresh.get("broker_halts")) is blocked
            acct.snapshot = fresh


def test_pending_fill_reserves_larger_of_estimate_and_actual_fee():
    from decimal import Decimal

    from alerts.trading.group_risk import exposure
    from alerts.trading.reconciliation import snapshot_exposure
    from test_trading_commands import snapshot

    data = snapshot().model_dump()
    data.update(
        opening_fee_rates={"ticket": "30"},
        orders=[
            dict(
                ticket="ticket",
                symbol=NAME,
                lots="0.01",
                open_price="1.10000",
                sl="1.09010",
                order_type="buy",
                commission="-0.10",
            )
        ],
    )
    account = SimpleNamespace(identity=data["identity"], snapshot=data)
    for commission, worst in [("-0.10", "10.20"), ("-0.60", "10.50")]:
        data["orders"][0]["commission"] = commission
        assert snapshot_exposure(data)[0]["ticket"] == Decimal(worst)
        assert exposure(account, {"ticket"}, data["captured_at"]) == (
            Decimal(worst),
            Decimal(worst),
        )


def test_final_tick_sealed_across_weekend_and_same_second_update(database):
    with database.begin() as db:
        acct, _, _ = weekend(db)
        acct.snapshot = {}
        rows = []
        for i, t in enumerate((CLOSE - 2000, CLOSE - 1000, CLOSE - 1000), 1):
            rows.append([t, f"1.0700{i}", "1.07010"])
            previous = acct.snapshot
            publish(db, acct, t, rows)
            snap = acct.snapshot
            acct.snapshot = previous
            snap["sequence"] = i
            sessions.retain_quotes(acct, snap, 1)
            acct.snapshot = snap
        assert acct.snapshot["last_verified_quotes"][NAME]["bid"] == "1.07003"
        saved = acct.snapshot
        publish(db, acct, SAT)
        weekend_snap = acct.snapshot
        acct.snapshot = saved
        sessions.retain_quotes(acct, weekend_snap, 2)
        assert weekend_snap["last_verified_quotes"][NAME] == saved["last_verified_quotes"][NAME]


@pytest.mark.parametrize("delay", [0, 2000])
def test_single_batch_and_shared_recovery(database, delay):
    with database.begin() as db:
        acct, p, state = weekend(db)
        ticks = [[S, "1.06800", "1.06810"], [S + delay, "1.06801", "1.06811"]]
        publish(db, acct, S + delay, ticks)
        first = opening_clock.resolve(db, acct, p, state, SAT, S + delay)
        other = opening_clock.resolve(
            db, acct, dict(p, deadline=S + 60000), state, SAT + 1, S + delay
        )
        assert first["start"] == other["start"] == S
        assert first["confirmed_at"] == other["confirmed_at"] == S + delay
        assert first["window"] == S + 300000 and other["window"] == S + 60000
        ticks[0][1] = "1.06799"
        publish(db, acct, S + delay, ticks)
        assert opening_clock.resolve(db, acct, p, state, SAT, S + delay)["terminal"] == "review"


def test_user_cutoff_also_caps_ordinary_fallback(database):
    with database.begin() as db:
        acct, p, state = weekend(db)
        prep = SimpleNamespace(value={"opening": dict(state, ordinary=True)})
        result = opening_execution.update(
            db, acct, None, SimpleNamespace(opening_policy_v3=p), prep, p["deadline"]
        )
        assert result["terminal"] == "skip" and result["reason"] == "OPENING_TIMEOUT"


def test_revised_forecast_preserves_only_same_closure(monkeypatch):
    from alerts.capabilities.context import CapabilityError

    p = dict(
        choice=dict(strategy="original_only", clock="first_recovery_v1"),
        clock="first_recovery_v1",
        expected=E,
        closure_id="same",
        source=dict(session_revision="v1"),
        price="1.06700",
    )
    current = dict(p, expected=E + 60000, source=dict(session_revision="v2"))
    monkeypatch.setattr(opening_policy, "build", lambda *args, **kwargs: dict(current))
    spec = SimpleNamespace(opening_policy=p)
    opening_policy.verify(None, None, spec, SAT)
    for key, value in [("closure_id", "another"), ("price", "1.06701")]:
        current[key] = value
        with pytest.raises(CapabilityError):
            opening_policy.verify(None, None, spec, SAT)
        current[key] = p[key]


def test_recovery_without_forecast_still_requires_two_ticks(database):
    with database.begin() as db:
        acct, p, state = weekend(db)
        p["expected"] = state["expected"] = None
        ticks = [[S, "1.06800", "1.06810"]]
        publish(db, acct, S, ticks)
        state = opening_clock.resolve(db, acct, p, state, SAT, S)
        assert "start" not in state
        ticks.append([S + 2000, "1.06801", "1.06811"])
        publish(db, acct, S + 2000, ticks)
        state = opening_clock.resolve(db, acct, p, state, SAT, S + 2000)
        assert state["start"] == S and state["window"] == S + 300000


@pytest.mark.parametrize("fault", ["reconnected", "overflow", "epoch", "nontradable"])
def test_batch_requires_continuity(database, fault):
    with database.begin() as db:
        acct, _, _ = weekend(db)
        if fault == "reconnected":
            acct.sequence = 0
        publish(
            db,
            acct,
            S + 10,
            [[S, "1.06700", "1.06710"], [S + 10, "1.06701", "1.06711"]],
            flags=[fault != "nontradable", True],
            epoch="two" if fault == "epoch" else "one",
            seq=5 if fault == "overflow" else 2,
        )
        assert sessions.status(acct, NAME, S + 10)["phase"] != "open"
