"""Regression cases from the EURUSD H4 close and expired protection incident."""

from types import SimpleNamespace as NS

import pytest
from sqlalchemy import select
from alerts.storage import Notification
from alerts.capabilities.context import CapabilityError
from alerts.trading import (
    entry_signal,
    pending_capabilities,
    service,
    workflow_issues,
    trend_pending,
)
from alerts.trading.schemas import PlanSpec
from test_trading_postgres import pg as pg, seed
from test_trading_trend_pending import rolling_spec
from test_trading_entry_modes import account_id as account_id


def test_resolution_timestamp_pg(pg):
    _, factory = pg
    seed(*pg)
    with factory.begin() as db:
        for payload in [{}, {"resolved_at": None}, {"resolved_at": 1798008005080}]:
            db.add(Notification(kind="trading", payload=payload))
        db.flush()
        assert len(list(db.scalars(select(Notification).where(workflow_issues.unresolved())))) == 2


def test_bounded_market_required(database, account_id, monkeypatch):
    with database.begin() as db:
        acct = service.account(db, account_id)
        monkeypatch.setattr(pending_capabilities, "admission", lambda _: True)
        step = PlanSpec.model_validate(
            rolling_spec(missed="chase", max_chase_r="0.2", window_minutes=5)
        ).steps[0]
        with pytest.raises(CapabilityError, match="追入"):
            pending_capabilities.require_admission(acct, step)
        pending_capabilities.require_admission(
            acct, PlanSpec.model_validate(rolling_spec()).steps[0]
        )


def test_legacy_close_waits_for_final_minute(monkeypatch):
    from alerts.trading import managed_exit

    source = PlanSpec.model_validate(rolling_spec()).steps[0].condition.signal
    end = 1798567200000
    monkeypatch.setattr(managed_exit, "scheduled_bars", lambda *args: [(end - 60000, end)])
    db = NS(scalar=lambda *_: None)
    sample = dict(
        input_revision=2728,
        bar=dict(
            start=end - 14400000,
            end=end,
            complete=False,
            observed_minutes=239,
            close="1.06337",
            source_confirmed=True,
            time_closed=True,
        ),
    )
    with pytest.raises(CapabilityError, match="尾"):
        entry_signal.require_close_tail(db, source, sample)
    sample["bar"].update(complete=True, observed_minutes=240, close="1.06339")
    entry_signal.require_close_tail(db, source, sample)

    def check():
        return entry_signal.freeze(
            sample["bar"],
            "1.06575",
            "below",
            "0.0021189836384287275",
            started=end - 86400000,
            cutoff=end + 500000,
            window_ms=300000,
            trend=True,
            previous="1.06713",
            prior_level="1.06582",
        )

    assert check()["execution_deadline"] == end + 300000
    sample["bar"]["close"] = "1.06576"
    assert check() is None


def test_gap_touch_only_inside_interval():
    rule = NS(direction="above", price="1.12")
    bars = [
        dict(start=0, end=60000, high="1.13", complete=True, source_confirmed=True),
        dict(start=60000, end=120000, high="1.11", complete=True, source_confirmed=True),
    ]
    assert not trend_pending.proven_touch(bars, rule, 1000, 120000)
    bars[1]["high"] = "1.12"
    assert trend_pending.proven_touch(bars, rule, 1000, 120000)
    assert not trend_pending.proven_touch(bars, rule, 1000, 119999)


def test_terminal_reservation_after_global_saturation(pg):
    from alerts import mt4_continuation as mt, display_observations as obs
    from alerts.storage import Base, ObservedMinute, now_ms
    from alerts.market_datasets import register_dataset
    from sqlalchemy import insert, func

    engine, factory = pg
    Base.metadata.create_all(engine)
    with factory.begin() as db:
        keys = []
        for name in ("old", "active"):
            identity = mt.identity_for(name, dict(environment="demo", broker="Dukascopy"), "EURUSD")
            register_dataset(
                db,
                identity,
                logical_symbol="EURUSD",
                label="EURUSD",
                calendar="utc0",
                precision=5,
                volume_kind="unavailable",
                volume_unit=None,
            )
            keys.append(identity.key)
        db.flush()
        db.execute(
            insert(ObservedMinute),
            [
                dict(
                    dataset_id=keys[0],
                    start=i * 60000,
                    epoch=1,
                    content={},
                    observed_at=i * 60000,
                    sequence=i,
                )
                for i in range(33024)
            ],
        )
        assert obs._has_capacity(db, keys[1], now_ms(), terminal=True)
        assert db.scalar(select(func.count()).select_from(ObservedMinute)) == 33024


def test_failure_detail(database, account_id):
    from alerts.trading import models as m
    from test_trading_commands import approved

    with database.begin() as db:
        acct = service.account(db, account_id)
        q = approved(db, acct)
        p = db.get(m.Plan, q.plan_id)
        service.event(
            db,
            acct,
            "management_blocked",
            dict(
                code="SOURCE_BINDING_CHANGED",
                message="已确认信号依据发生变化",
                context={"private": "hidden"},
            ),
            plan_id=p.id,
        )
        db.flush()
        event = next(
            e for e in service.plan_view(db, p)["timeline"] if e["kind"] == "management_blocked"
        )
        assert event["payload"] == dict(
            code="SOURCE_BINDING_CHANGED", message="已确认信号依据发生变化"
        )


@pytest.mark.parametrize("continuous", [False, True])
def test_eurusd_protection_through_seven_days(database, account_id, monkeypatch, continuous):
    from alerts import storage
    from alerts.trading import management, models as m
    from test_trading_handoff import external_order, external_spec, prepare

    with database.begin() as db:
        acct = service.account(db, account_id)
        order = dict(external_order("90001"), lots="0.08", open_price="1.06953", sl="1.07500")
        acct.snapshot = {**acct.snapshot, "orders": [order]}
        acct.snapshot["quotes"]["EURUSD"].update(bid="1.06940", ask="1.06950")
        body = external_spec([order])
        end = storage.now_ms() + 168 * 3600000
        body.update(expires_at=end)
        if continuous:
            body.update(expires_at=None, management_end="until_flat")
        request = prepare(db, acct, body)
        service.apply_plan(db, acct, request)
        workflow_issues.scan(db, acct, end - 3600000)
        db.flush()
        notices = lambda: [
            e.payload["reason"]
            for e in db.scalars(select(m.Event).where(m.Event.kind == "workflow_issue"))
        ]
        assert ("expiring" in notices()) != continuous
    with database.begin() as db:
        at = end + 1000
        monkeypatch.setattr(storage, "datetime", NS(now=lambda tz: NS(timestamp=lambda: at / 1000)))
        acct = service.account(db, account_id)
        acct.observed_at = at
        acct.snapshot = {
            **acct.snapshot,
            "captured_at": at,
            "quotes": {
                "EURUSD": dict(bid="1.06267", ask="1.06275", observed_at=at, broker_time="native")
            },
        }
        management.tick(db, acct)
        management.tick(db, acct)
        workflow_issues.scan(db, acct, at)
        workflow_issues.scan(db, acct, at + 1)
        db.flush()
        commands = list(db.scalars(select(m.Command)))
        if continuous:
            assert len(commands) == 1 and commands[0].payload["action"] == "modify"
            assert float(commands[0].payload["sl"]) == 1.06953
        else:
            assert not commands and notices().count("expired") == 1
            assert db.get(m.Plan, request.plan_id).state == "expired"
