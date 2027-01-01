"""No network access. Simulate the market clock and broker, retain persisted OMS state."""

from types import SimpleNamespace as NS

import pytest
from alerts.capabilities.context import CapabilityError
from alerts.storage import Preference, now_ms
from alerts.trading import entry_preparation, entry_signal, management, service
from alerts.trading import entry_quality as eq
from alerts.trading import models as m
from alerts.trading import quality_watch as watch
from alerts.trading import schemas as s
from alerts.trading.candle_quality import STRICT, policy_digest
from sqlalchemy import select
from test_trading_commands import snapshot
from test_trading_entry_modes import account_id as account_id
from test_trading_entry_modes import pending_spec
from test_trading_management import roundtrip

from adapters.mt4.agent.mock import MockTerminal


def body():
    value = pending_spec()
    first = value["steps"][0]
    first["intent"].update(
        order_type="sell",
        price="1.10000",
        sizing="risk_budget_usd_v1",
        lots="0.10",
        max_loss_usd="10",
    )
    first["condition"] = dict(
        kind="price_signal",
        source="price_signal_v1",
        signal=dict(
            direction="below",
            base="1.10000",
            timeframe="H4",
            composite_id="test",
            revision_id="test",
            calendar="ny17",
        ),
    )
    return value


def test_pending_save_is_never_approved(database, account_id, monkeypatch):
    def unavailable(*args):
        eq.quality_error("TAIL_MISSING", 123)

    monkeypatch.setattr(entry_signal, "bind", unavailable)
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = service.save_plan(
            db,
            acct,
            s.SavePlan(
                account_id=acct.id, expected_version=0, idempotency_key="quality-test", spec=body()
            ),
        )
        plan = service.plan(db, acct, draft["id"])
        stamp = draft["spec"]["steps"][0]["condition"]["signal"]["quality"]
        assert stamp["policy"] == "unverified" and stamp["bar_start"] == 123
        assert service.preview(db, acct, plan)["issues"] == ["QUALITY_UNVERIFIED"]
        with pytest.raises(CapabilityError):
            entry_preparation.approve(
                db,
                acct,
                s.ApprovePlan(
                    account_id=acct.id,
                    plan_id=plan.id,
                    version=1,
                    digest=draft["digest"],
                    idempotency_key="test-approve",
                ),
            )
        assert not plan.approved_version and not db.scalar(select(m.Command))


def authorize(db, acct, pid, step, until):
    cfg = dict(
        policy=STRICT,
        policy_hash=policy_digest(STRICT, "H4"),
        until=until,
        enabled=True,
        reviewed=True,
        replay="fixture",
    )
    db.add(Preference(key=eq.grant_key(acct, pid, step), value=cfg))
    db.flush()


@pytest.mark.parametrize("withdraw", ["never", "queued", "in_review", "after_fill"])
def test_quality_receipt(database, account_id, monkeypatch, tmp_path, withdraw):
    from alerts.config import settings

    monkeypatch.setattr(settings, "oms_compute_pairs", frozenset([f"{account_id}:EURUSD"]))
    from alerts.trading import bridge

    def revoke(db):
        row = db.scalars(
            select(Preference).where(Preference.key.startswith("oms.candle-quality."))
        ).one()
        row.value = {**row.value, "enabled": False}
        db.flush()

    from alerts.composite_series import period
    from alerts.trading import inputs, managed_exit

    clock = now_ms()
    end = period(clock, "H4", "ny17")[0]

    def chart(db, source, symbol, at, count, *, before=None):
        last = before or at
        return [
            dict(
                start=last - 14400000 if last == end else clock,
                end=last,
                complete=True,
                observed_minutes=240,
                input_revision=7,
                composite_revision_id="test",
                source_confirmed=True,
                open="1.10000",
                low="1.09990",
                high="1.10020",
                close="1.09990",
            )
        ]

    monkeypatch.setattr(managed_exit, "candles", chart)
    monkeypatch.setattr(eq, "source_context", lambda *args: ("private", end, 7, ({}, {}), 0, end))
    monkeypatch.setattr(watch, "atr_evidence", lambda *args: "unchanged")

    def bind(db, acct, step, data, at, pid):
        authorize(db, acct, pid, step, clock + 120000)
        _, stamp = eq.bind_policy(db, step.condition.signal, "EURUSD", end, STRICT, pid)
        data["condition"]["signal"]["quality"] = stamp

    monkeypatch.setattr(entry_signal, "bind", bind)
    monkeypatch.setattr(
        entry_signal, "periods", lambda *args: iter([(clock, clock + 1)] if args[-1] > end else [])
    )

    def verify(db, acct, step, at, frozen):
        watch.verify_frozen(db, step, frozen, at)
        return {}

    monkeypatch.setattr(entry_signal, "verify_source", verify)
    monkeypatch.setattr(
        inputs,
        "candle_capture_bar",
        lambda *args, **kwargs: dict(
            bar=chart(None, None, None, clock + 1, 1)[0],
            atr="0.002",
            run_id="demo",
            history_revision="h",
            input_revision=7,
        ),
    )
    original = eq.evaluate

    def evaluate(db, source, symbol, at, policy, **kw):
        previous, bar, baseline, level, proof = original(db, source, symbol, end, policy)
        if kw.get("cutoff"):
            bar = chart(None, None, None, clock + 1, 1)[0]
        return previous, bar, baseline, level, proof

    monkeypatch.setattr(eq, "evaluate", evaluate)
    monkeypatch.setattr(watch, "evaluate", evaluate)
    with database.begin() as db:
        acct = service.account(db, account_id)
        draft = service.save_plan(
            db,
            acct,
            s.SavePlan(
                account_id=acct.id, expected_version=0, idempotency_key="quality-test", spec=body()
            ),
        )
        plan = service.plan(db, acct, draft["id"])
        entry_preparation.approve(
            db,
            acct,
            s.ApprovePlan(
                account_id=acct.id,
                plan_id=plan.id,
                version=1,
                digest=draft["digest"],
                idempotency_key="test-approve",
            ),
        )
        service.control_plan(
            db,
            acct,
            s.ControlPlan(
                account_id=acct.id,
                plan_id=plan.id,
                version=1,
                control="activate",
                idempotency_key="test-start",
            ),
        )
        clock = entry_preparation.prepared(db, plan).value["started_at"]
        monkeypatch.setattr(management, "now_ms", lambda: clock + 100)
        management.tick(db, acct)
    with database.begin() as db:
        management.tick(db, service.account(db, account_id))
        (cmd,) = db.scalars(select(m.Command))
        assert cmd.payload["order_type"] == "sell"
        decision = db.scalars(select(m.Event).where(m.Event.kind == "market_close_checked")).one()
        assert decision.payload["outcome"] == "hit"
        assert decision.payload["evidence"]["threshold"]
    if withdraw in {"queued", "in_review"}:
        with database.begin() as db:
            acct = service.account(db, account_id)
            before = list(acct.snapshot["orders"])
            if withdraw == "queued":
                revoke(db)
            else:

                def delayed(db, *args):
                    result = verify(db, *args)
                    revoke(db)
                    return result

                monkeypatch.setattr(entry_signal, "verify_source", delayed)
            assert bridge.dispatch(db, acct, 1) is None
        with database.begin() as db:
            acct = service.account(db, account_id)
            management.tick(db, acct)
            assert not bridge.dispatch(db, acct, 1)
            (cmd,) = db.scalars(select(m.Command))
            assert cmd.state == "rejected" and cmd.result["code"] == "QUALITY_DISABLED"
            assert acct.snapshot["orders"] == before
            assert len(db.scalars(select(m.Plan)).all()) == 1
        return
    terminal = MockTerminal(tmp_path / "quality.db", snapshot().model_dump())
    try:
        frame, receipt = roundtrip(database, account_id, terminal)
        assert receipt["state"] == "succeeded"
        assert receipt["evidence"]["order"]["sl"] == frame["payload"]["sl"]
        if withdraw == "after_fill":
            with database.begin() as db:
                revoke(db)
            with database.begin() as db:
                acct = service.account(db, account_id)
                management.tick(db, acct)
                assert len(db.scalars(select(m.Plan)).all()) == 1
                (cmd,) = db.scalars(select(m.Command))
                assert cmd.state == "succeeded"
                (order,) = acct.snapshot["orders"]
                assert order["sl"] == frame["payload"]["sl"]
                assert order["tp"] == frame["payload"]["tp"]
    finally:
        terminal.close()


def test_wait_restart_and_late():
    state = {}
    for delay in [5, 15, 30, 60, 60]:
        state = watch.wait_state(state, "UNCONFIRMED", 1, 2, 300000, 500, 1)
        assert state["next_check"] == 500 + delay * 1000
    state = watch.wait_state(state, "UNCONFIRMED", 1, 2, 300000, 300000, 1)
    assert watch.describe(state)["requires_review"] and state["next_check"] is None
    assert state["quality_reason"] == "MISSED_VERIFICATION"


@pytest.mark.parametrize("count", [1, 10, 50])
def test_idle_no_history(count):
    for _ in range(count):
        assert (
            watch.observe_entry(
                None, None, None, None, NS(condition=NS(signal=None)), 0, 50, {"next_check": 100}
            )
            is None
        )


@pytest.mark.parametrize("frame", ["H1", "H4", "D1"])
@pytest.mark.parametrize("symbol", ["EURUSD", "USDCAD", "XAUUSD"])
def test_trend_freeze_and_append_only(monkeypatch, frame, symbol):
    from alerts.trading import inputs, managed_exit

    unit = {"H1": 1, "H4": 4, "D1": 24}[frame] * 3600000
    bars = [
        dict(
            start=i * unit,
            end=(i + 1) * unit,
            open="10",
            high="12",
            low="8",
            close="9" if i == 19 else "11",
            observed_minutes=unit // 60000,
            complete=i != 0,
            source_confirmed=True,
            input_revision=1,
            composite_revision_id="r",
        )
        for i in range(20)
    ]
    at = 20 * unit
    source = s.PriceSignal(
        basis="trend",
        direction="below",
        timeframe=frame,
        calendar="utc0",
        revision_id="r",
        composite_id="c",
        history_version_id="h",
        points=[dict(start=i * unit, price="10", field="price") for i in [1, 2]],
    )
    db = NS(get_transaction=lambda: None, get=lambda *args: None, scalar=lambda *args: None)
    monkeypatch.setattr(managed_exit, "candles_covering", lambda *args: bars)
    monkeypatch.setattr(
        eq,
        "source_context",
        lambda *_: ("private", at, bars[-1]["input_revision"], ({}, {}), 0, at),
    )
    monkeypatch.setattr("alerts.trading.candle_quality.source_context", eq.source_context)
    monkeypatch.setattr(entry_signal, "periods", lambda *args: iter(()))

    def sample(*args, **kw):
        return dict(
            bar=bars[-1],
            history_revision=str(bars[-1]["input_revision"]),
            input_revision=bars[-1]["input_revision"],
            atr="1",
            run_id="run",
            algorithm="observed",
        )

    monkeypatch.setattr(inputs, "candle_capture_bar", sample)
    monkeypatch.setattr(inputs, "confirmed_page", lambda *_: dict(**sample(), bars=bars[-16:]))
    level, stamp = eq.bind_policy(db, source, symbol, at, STRICT, "demo")
    assert level == 10
    source = source.model_copy(update={"quality": s.EntryQuality.model_validate(stamp)})
    step = NS(condition=NS(signal=source), intent=NS(symbol=symbol))
    hit, candidate = watch.inspect_close(db, step, at - unit, at, at)
    assert hit
    signal = dict(
        **candidate, execution_deadline=at + 1000, **watch.with_atr(db, source, candidate, at)
    )
    for bar in bars:
        bar["input_revision"] = 2
    watch.verify_frozen(db, step, signal, at + 100)
    db.scalar = lambda *_: unit
    with pytest.raises(CapabilityError, match="修订"):
        watch.verify_frozen(db, step, signal, at + 100)
    with pytest.raises(CapabilityError, match="过期"):
        watch.verify_frozen(db, step, signal, at + 1000)
    bars[-2]["complete"] = False
    with pytest.raises(CapabilityError):
        watch.inspect_close(db, step, at - unit, at, at)


def test_first_unknown_never_skipped(monkeypatch):
    states = {}
    db = NS(get=lambda *_: NS(input_revision=1), flush=lambda: None)
    plan = NS(id="p")
    step = NS(
        condition=NS(signal=NS(revision_id="r", window_minutes=1, timeframe="H1", calendar="utc0"))
    )

    def run(at):
        return watch.observe_entry(
            db, None, plan, NS(entry_deadline=99999999), step, 1, at, dict(states)
        )

    monkeypatch.setattr(watch, "_state", lambda *a: states.update(a[-1]))
    monkeypatch.setattr(watch, "require_grant", lambda *a: None)
    monkeypatch.setattr(entry_signal, "periods", lambda *a: iter([(0, 1000), (1000, 2000)]))
    calls = []

    def missing(*args):
        calls.append(args[2])
        eq.quality_error("TAIL_MISSING")

    monkeypatch.setattr(watch, "inspect_close", missing)
    assert not run(2000) and not run(3000)
    assert calls == [0]
    assert not run(61000)
    assert states["quality_review"] and states["cursor"] == 1
    assert not run(62000) and calls == [0, 0]


def test_policy_revoke_and_cross_account(database, account_id):
    with database.begin() as db:
        acct = service.account(db, account_id)
        step = s.PlanSpec.model_validate(body()).steps[0]
        authorize(db, acct, "plan", step, 100)
        assert eq.grant(db, acct, "plan", step, 99) == STRICT
        assert eq.grant(db, acct, "plan", step, 100) is None
        assert eq.grant(db, acct, "other", step, 99) is None
        assert eq.grant(db, NS(id="other", identity=acct.identity), "plan", step, 99) is None
        assert (
            eq.grant(db, NS(id=acct.id, identity={"environment": "live"}), "plan", step, 99) is None
        )
        row = db.get(Preference, eq.grant_key(acct, "plan", step))
        row.value = {**row.value, "enabled": False}
        db.flush()
        assert eq.grant(db, acct, "plan", step, 99) is None


def test_incremental_ordinal_preserves_weekend(monkeypatch):
    from alerts.trading import candle_quality, managed_exit
    from alerts.trading.domain import digest

    ctx = ("private", 0, 8, ({}, {}), 0, 900)
    source = NS(
        quality=NS(
            basis_hash="fixed",
            calendar_hash=digest(["ny17", 0, ctx[3]]),
            anchor_distance=2,
            policy=STRICT,
        ),
        direction="below",
        calendar="ny17",
        revision_id="r",
        points=[NS(start=0, price="10"), NS(start=2, price="12")],
    )
    step = NS(condition=NS(signal=source), intent=NS(symbol="EURUSD"))
    checkpoint = dict(
        ordinal=4, basis="fixed", observed_at=5, threshold="14", close="16", checked_revision=8
    )
    rows = [dict(start=4, end=5, close="16"), dict(start=400, end=401, close="16")]
    monkeypatch.setattr(candle_quality, "source_context", lambda *a: ctx)
    monkeypatch.setattr(
        candle_quality,
        "read_quality",
        lambda *a, **kw: {i: candle_quality.Facts(i, i + 1, "H4", "A", "OK") for i in [4, 400]},
    )
    monkeypatch.setattr(managed_exit, "candles", lambda *a, **kw: rows)
    assert watch.advance_trend(None, step, checkpoint, 400, 401, 402)["threshold"] == "15.0"
    rows[-1]["close"] = "14"
    assert watch.advance_trend(None, step, checkpoint, 400, 401, 402) is None


@pytest.mark.parametrize("count", [1, 10, 50])
def test_observation_cache_is_scoped(monkeypatch, count):
    tx = object()
    db = NS(
        info={},
        get_transaction=lambda: tx,
        execute=lambda _: NS(one_or_none=lambda: (version, 500)),
    )
    source = NS(
        composite_id="c",
        revision_id="r",
        history_version_id="h",
        mapping_id="m",
        calendar="NY17",
        timeframe="H4",
        points=[NS(start=2)],
    )
    reads = []
    version = 1

    def load(*args):
        reads.append(args[-1])
        return [dict(start=args[-1], input_revision=version, composite_revision_id="r")]

    monkeypatch.setattr("alerts.trading.managed_exit.candles_covering", load)

    def query(account="a", scope="private", profile="winter", at=600):
        ctx = (scope, 0, version, ({}, {"id": profile}), 0, 500)
        return eq.watch_rows(db, source, "EURUSD", at, 500, account, ctx, tail=False)

    for _ in range(count):
        query()
    assert reads == [2]
    query(None)
    query(None)
    query("b")
    query(scope="other")
    query(profile="summer")
    assert len(reads) == 6
    source.points[0].start = 1
    assert query()[0]["start"] == 1
    version = 2
    assert query()[0]["input_revision"] == 2
    tx = object()
    query()
    query(at=601)
    assert len(reads) == 10
    with pytest.raises(CapabilityError):
        eq.watch_rows(
            db, source, "EURUSD", 601, 500, "a", ("private", 0, 1, ({}, {}), 0, 500), tail=False
        )


def test_compute_wildcard_is_account_scoped():
    from alerts.trading.market_compute import covers

    pairs = {"demo-a:*", "demo-b:EURUSD"}
    for symbol in ("EURUSD", "USDCAD", "XAUUSD", "NEW"):
        assert covers(pairs, "demo-a", symbol)
        assert not covers(pairs, "other", symbol)
    assert covers(pairs, "demo-b", "EURUSD")
    assert not covers(pairs, "demo-b", "USDCAD")
