"""Offline EURUSD H1 fixture. No user account or live data."""

from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .. import runtime_health
from .. import storage as st
from ..config import settings
from ..trading import bridge, management, service, workflow_actions
from ..trading import models as m
from ..trading import schemas as s
from .market import Tape, synthetic_snapshot
from .terminal import VirtualTerminal

START = 1791277200000
HOUR = 3600000
ACCOUNT = "isolated"


def example(buy):
    direction = 1 if buy else -1

    def level(ticks):
        return str(Decimal("1.10000") + direction * Decimal("0.00001") * ticks)

    signal = dict(
        direction="above" if buy else "below",
        basis="trend",
        timeframe="H1",
        composite_id="chart",
        revision_id="rev",
        calendar="ny17",
        points=[
            dict(start=START - n * HOUR, field="price", price=level(200 - n * 10)) for n in (3, 1)
        ],
        trend_pending_v1={"missed": "wait"},
    )
    common = dict(
        symbol="EURUSD",
        rule_version="v1",
        max_loss_usd="40",
        max_spread="0.00030",
        max_deviation="0.00020",
    )
    return dict(
        title="EURUSD H1",
        schema_version=2,
        max_account_risk_usd="400",
        entry_policy=dict(mode="touch_v1", parts=3),
        expires_at=None,
        management_end="until_flat",
        notify_ntfy=True,
        steps=[
            dict(
                id="entry",
                module="entry",
                condition=dict(kind="price_signal", source="price_signal_v1", signal=signal),
                intent=dict(
                    **common,
                    action="open",
                    lots="0.03",
                    price=level(200),
                    order_type="buy_stop" if buy else "sell_stop",
                    sl=level(0),
                    tp=level(800),
                ),
            ),
            dict(
                id="protect",
                module="protection",
                after="entry",
                condition=dict(
                    kind="at_or_above" if buy else "at_or_below",
                    source="mt4_exit_v1",
                    threshold=level(400),
                ),
                intent=dict(
                    **common,
                    action="modify",
                    position_step="entry",
                    sl_policy="entry_break_even_v1",
                ),
            ),
        ],
    )


def dealer_closures(symbol):
    gold = symbol == "XAUUSD"
    daily = (
        [dict(start=d * 1440 + 17 * 60, end=d * 1440 + 18 * 60) for d in range(4)] if gold else []
    )
    return [*daily, dict(start=4 * 1440 + 17 * 60, end=6 * 1440 + (18 if gold else 17) * 60)]


def seed(
    db,
    snap,
    first=START - 6 * HOUR,
    *,
    symbol="EURUSD",
    at=START,
    composite="chart",
    revision="rev",
    suffix="",
    closed_interval=None,
):
    # Only the isolated dealer is governed by this synthetic NY17 schedule.
    # The real bound revision is still verified before freezing a validation.
    evidence = "https://github.com/hezongyi/market-watch/blob/9472f5e3/backend/alerts/domain.py"
    profile = dict(
        revision="isolated-ny17-v1",
        source_session=dict(
            source="isolated",
            channel="tape",
            environment="simulation",
            provider_symbol=symbol,
            account_scope="public",
            timezone="America/New_York",
            reviewed_start=st.instant(first - first % 60000).isoformat(),
            reviewed_end=st.instant(at - at % 60000 + 366 * 24 * HOUR).isoformat(),
            evidence_url=evidence,
            applicability="Isolated virtual dealer only. No broker schedule certification.",
            weekly_closures=dealer_closures(symbol),
        ),
        closures=[],
    )
    manifest = {"calendar_profile": profile}
    if closed_interval:
        left, right = closed_interval
        manifest["calendar_profile"] = {
            **profile,
            "closures": [
                dict(
                    start=st.instant(left).isoformat(),
                    end=st.instant(right).isoformat(),
                    reason="Verified closed interval in frozen validation input",
                    source=evidence,
                )
            ],
        }
    rules = dict(aggregation_calendar="ny17", symbol=symbol)
    scope = "workspace:default"
    for row in (
        st.Instrument(
            id="lab" + suffix,
            label="Demo",
            source="isolated",
            symbol=symbol,
            calendar="ny17",
            calendar_profile=profile,
            precision=5,
        ),
        st.MarketDataset(
            id="feed" + suffix,
            instrument_id="lab" + suffix,
            logical_symbol=symbol,
            identity={"source": "isolated"},
            volume_kind="ticks",
        ),
        st.RealtimeMapping(
            id="map" + suffix,
            dataset_id="feed" + suffix,
            target_dataset_id="feed" + suffix,
            permission_scope=scope,
            match={},
        ),
        st.HistoryVersion(
            id="past" + suffix,
            dataset_id="feed" + suffix,
            start=first,
            end=at,
            cursor=at,
            status="published",
            manifest=manifest,
        ),
        st.MarketComposite(
            id=composite,
            instrument_id="lab" + suffix,
            dataset_id="feed" + suffix,
            mapping_id="map" + suffix,
            permission_scope=scope,
            rules=rules,
            active_revision_id=revision,
        ),
        st.CompositeRevision(
            id=revision,
            composite_id=composite,
            history_version_id="past" + suffix,
            mapping_id="map" + suffix,
            seam=at,
            rules=rules,
            request_id="initial" + suffix,
            activated_at=at,
        ),
    ):
        db.add(row)
        db.flush()
    if suffix:
        return
    db.add(
        m.Account(
            id=ACCOUNT,
            identity=snap["identity"],
            token_hash=bridge.digest_token("isolated"),
            enabled=True,
            snapshot=dict(snap, gateway_workflow=14),
            generation=1,
            sequence=1,
            observed_at=at,
        )
    )
    db.flush()
    db.merge(st.Preference(key="oms.minimum_workflow_format", value={"minimum": 1}))
    heartbeat(db)


def heartbeat(db):
    for role in runtime_health.TRADING_ROLES:
        db.merge(
            st.Preference(
                key=runtime_health.key(role),
                value=dict(
                    role=role,
                    state="idle",
                    checked_at=st.now_ms(),
                    last_success_at=st.now_ms(),
                    stale_after_ms=15000,
                    watermark={"workflow": 14},
                ),
            )
        )
    db.flush()


def start(db, spec, suffix=""):
    acct = service.account(db, ACCOUNT)
    ctx = SimpleNamespace(session="isolated", workflow=True)
    draft = service.save_plan(
        db,
        acct,
        s.SavePlan(
            account_id=ACCOUNT, expected_version=0, idempotency_key="draft" + suffix, spec=spec
        ),
    )
    row = db.get(m.Plan, draft["id"])
    review = workflow_actions.preview(db, acct, row, ctx)
    if review["issues"]:
        raise ValueError(review["issues"])
    auth = review["activation"]
    q = s.ApproveAndStart(
        account_id=ACCOUNT,
        plan_id=row.id,
        version=1,
        digest=draft["digest"],
        idempotency_key="review" + suffix,
        token=auth["token"],
        expires=auth["expires"],
    )
    workflow_actions.start(db, acct, q, ctx)
    return row.id


def sync(db, terminal):
    acct = service.account(db, ACCOUNT)
    snap = terminal.snapshot()
    snap["sequence"] = acct.sequence + 1
    bridge.sync(db, acct, 1, s.Snapshot.model_validate(snap))


def step(factory, terminal):
    with factory.begin() as db:
        heartbeat(db)
        management.tick(db, service.account(db, ACCOUNT))
    with factory.begin() as db:
        frame = bridge.dispatch(db, service.account(db, ACCOUNT), 1)
    if frame:
        receipt = terminal.execute(frame)
        with factory.begin() as db:
            bridge.receipt(db, service.account(db, ACCOUNT), 1, s.Receipt.model_validate(receipt))
            sync(db, terminal)
        return frame["payload"]


def run(buy):
    if settings.database_url != "sqlite://":
        raise RuntimeError("Sandbox required")
    tape = Tape(START - 6 * HOUR)
    for at in range(tape.at, START + 1, 60000):
        tape.advance(at)
        tape.quote("EURUSD", "1.10000", "1.10010")
    snap = synthetic_snapshot(tape)
    terminal = VirtualTerminal(tape, snap)
    engine = create_engine("sqlite://")
    token = st._simulation_clock.set(tape)
    try:
        settings.oms_watch_accounts = frozenset({ACCOUNT})
        settings.oms_touch_accounts = frozenset({ACCOUNT})
        settings.oms_trend_pending_accounts = frozenset({ACCOUNT})
        st.bootstrap(engine)
        factory = sessionmaker(engine, expire_on_commit=False, info={"simulation_feed": tape})
        with factory.begin() as db:
            seed(db, snap)
            start(db, example(buy))
        trace = []
        for offset, ticks in [
            (0, 0),
            (HOUR, 0),
            (HOUR + 1000, 210),
            (HOUR + 2000, 420),
            (HOUR + 3000, 820),
        ]:
            while tape.at + 60000 < START + offset:
                tape.advance(tape.at + 60000)
                tape.quote("EURUSD", "1.10000", "1.10010")
            tape.advance(START + offset)
            bid = Decimal("1.10000") + Decimal("0.00001") * (
                (ticks - 10 if buy else -ticks) if ticks else 0
            )
            tape.quote("EURUSD", str(bid), str(bid + Decimal("0.00010")))
            with factory.begin() as db:
                heartbeat(db)
                sync(db, terminal)
            actions = []
            for _ in range(5):
                if payload := step(factory, terminal):
                    actions.append([payload["action"], payload.get("price"), payload.get("sl")])
            with factory.begin() as db:
                book = terminal.snapshot()
                trace.append(
                    dict(
                        offset=offset,
                        actions=actions,
                        state=db.query(m.Plan).one().state,
                        orders=[
                            [o["status"], o["lots"], o["open_price"], o["sl"], o["tp"]]
                            for o in book["orders"] + book["history"]
                        ],
                    )
                )
        with factory.begin() as db:
            events = [
                e.kind
                for e in db.query(m.Event).order_by(
                    m.Event.__table__.c.observed_at, st.text("rowid")
                )
            ]
        return dict(
            side="buy" if buy else "sell",
            trace=trace,
            events=events,
            issues=verify(buy, trace, events),
        )
    finally:
        terminal.close()
        engine.dispose()
        st._simulation_clock.reset(token)


def verify(buy, trace, events):
    """Hand calculated EURUSD oracle. Independent from projection and matching."""
    first, rolled, target = (
        ("1.102000", "1.10210", "1.10800") if buy else ("1.098000", "1.09790", "1.09200")
    )
    issues = []
    for i, phase in enumerate(trace):
        status = ["pending", "pending", "position", "position", "closed"][i]
        price = rolled if i else first
        sl = "1.10000" if i < 3 else rolled
        if phase["orders"] != [[status, "0.01", price, sl, target]] * 3:
            issues.append(f"book-{i}")
        expected = [
            ["open", first, sl],
            ["modify", rolled, None],
            None,
            ["modify", None, rolled],
            None,
        ][i]
        if phase["actions"] != ([expected] * 3 if expected else []):
            issues.append(f"actions-{i}")
        if phase["state"] != ("completed" if i == 4 else "active"):
            issues.append(f"state-{i}")
    if len(trace) != 5 or [
        k
        for k in events
        if k in {"broker_entry_filled", "position_closed_by_broker", "plan_completed"}
    ] != (["broker_entry_filled"] * 3 + ["position_closed_by_broker"] * 3 + ["plan_completed"]):
        issues.append("lifecycle")
    return issues


def validation_fixture(buy=True):
    """An explicit fixed seed shared by the CLI and isolated regression tests."""
    tape = Tape(START - 6 * HOUR)
    for at in range(tape.at, START + 1, 60000):
        tape.advance(at)
        tape.quote("EURUSD", "1.10000", "1.10010")
    snap = synthetic_snapshot(tape)
    keys = (
        "balance",
        "equity",
        "free_margin",
        "pending_gtc_v1",
        "file_pending_gtc_v1",
        "ticket_identity_v1",
        "file_ticket_identity_v1",
        "pending_fill_identity_v1",
        "trading_allowed",
        "broker_credit",
        "closed_net",
        "pending_expiry_v1",
        "split_pending_expiry_v1",
        "pending_expiry_receipt_v1",
    )
    return dict(
        at=START,
        bars=tape.closed("EURUSD", "H1", START),
        contract=snap["instruments"][0],
        terms={},
        spec=example(buy),
        quote=tape.quotes["EURUSD"],
        source={"timeframe": "H1"},
        account={k: snap[k] for k in keys},
    )
