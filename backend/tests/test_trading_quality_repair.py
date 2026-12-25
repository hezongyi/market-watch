"""Exercise OMS outbox through the composite recheck write path without a network."""

import pytest
from alerts import composite_preparation, composite_recheck
from alerts.storage import CompositeInputEvent, CompositePreparation, CompositeRevision, Preference
from alerts.trading import entry_quality, schemas
from alerts.trading import models as m
from alerts.trading import quality_repair as repair
from alerts.trading.candle_quality import STRICT, policy_digest
from sqlalchemy import select
from test_composite_preparation import answer, ready
from test_market_contracts import minute
from test_trading_entry_modes import account_id as account_id
from test_trading_quality_watch import authorize, body

AT = 165725000


@pytest.fixture
def queued(database, account_id, monkeypatch):
    rid = ready(database, monkeypatch)
    ownership = composite_preparation.claim(rid)
    composite_preparation.commit(
        ownership, answer(ownership, rows=(), result={"status": "empty_success"})
    )
    monkeypatch.setattr(composite_recheck, "now_ms", lambda: AT)
    monkeypatch.setattr(repair, "now_ms", lambda: AT)
    with database.begin() as db:
        acct = db.get(m.Account, account_id)
        revision = db.get(CompositeRevision, rid)
        plan = m.Plan(account_id=account_id, version=1, approved_version=1, state="active")
        db.add(plan)
        db.flush()
        data = body()
        data["steps"][0]["condition"]["signal"].update(
            composite_id=revision.composite_id,
            revision_id=rid,
            mapping_id=revision.mapping_id,
            history_version_id=revision.history_version_id,
            quality=dict(plan_id=plan.id, policy=STRICT, policy_hash=policy_digest(STRICT, "H4")),
        )
        step = schemas.PlanSpec.model_validate(data).steps[0]
        db.add(
            m.Revision(
                plan_id=plan.id, version=1, account_id=account_id, spec=data, digest="x" * 64
            )
        )
        authorize(db, acct, plan.id, step, AT + 7200000)
        db.add(
            m.ConditionState(
                plan_id=plan.id,
                version=1,
                step_id=step.id,
                evidence={"pending_bar": ownership["start"]},
            )
        )
        db.flush()

        def queue(now, version):
            return repair.enqueue(
                db,
                step.condition.signal,
                acct,
                plan,
                step,
                {"gap": [ownership["start"], ownership["end"]]},
                now,
                AT + 7200000,
                version,
            )

        assert queue(AT, 0) == "queued"
        assert queue(AT, 0) == "queued"
        item = db.scalars(select(Preference).where(Preference.key.startswith(repair.PREFIX))).one()
        assert len(item.value["attempts"]) == 1
        return ownership, rid, item.key, entry_quality.grant_key(acct, plan.id, step)


@pytest.mark.parametrize("mode", ["empty", "observed", "revoked", "expired", "provider_failure"])
def test_durable_repair(database, queued, monkeypatch, mode):
    own, rid, key, grant = queued
    calls = []

    def fetch(adapter, identity, start, end, **kw):
        calls.append((start, end))
        if mode == "provider_failure":
            raise RuntimeError("test source unavailable")
        if mode == "observed":
            return answer(own, rows=(minute(start, volume="3"),))
        return answer(own, rows=(), result={"status": "empty_success"})

    monkeypatch.setattr("alerts.source_history_store.shared_page", fetch)
    if mode == "revoked":
        with database.begin() as db:
            row = db.get(Preference, grant)
            row.value = {**row.value, "enabled": False}
    if mode == "expired":
        monkeypatch.setattr(repair, "now_ms", lambda: AT + 7200000)
    repair.pump()
    repair.pump()
    with database.begin() as db:
        result = db.get(Preference, key).value
        expected = {
            "revoked": "skipped",
            "expired": "skipped",
            "observed": "updated",
            "empty": "unconfirmed",
            "provider_failure": "unavailable",
        }
        assert result["status"] == expected[mode]
        assert len(calls) == int(mode not in ("revoked", "expired"))
        assert db.get(CompositePreparation, rid).input_revision == int(mode == "observed")
        if mode == "observed":
            assert db.scalar(select(CompositeInputEvent)).input_manifest["reason"] == "gap_recheck"
        assert db.scalar(select(m.Command)) is None


def test_retry_budget_and_recover_claim_after_crash(database, queued):
    own, rid, key, _ = queued
    with database.begin() as db:
        item = db.get(Preference, key)
        plan = db.get(m.Plan, item.value["plan"])
        acct = db.get(m.Account, plan.account_id)
        step = schemas.PlanSpec.model_validate(db.get(m.Revision, (plan.id, 1)).spec).steps[0]

        def enqueue(after, version):
            return repair.enqueue(
                db,
                step.condition.signal,
                acct,
                plan,
                step,
                {"gap": [own["start"], own["end"]]},
                AT + after,
                AT + 7200000,
                version,
            )

        assert repair.claim(db, AT)
        assert enqueue(59000, 0) == "queued"
        assert len(item.value["attempts"]) == 1
        assert enqueue(61000, 0) == "queued"
        assert len(item.value["attempts"]) == 2
        assert repair.claim(db, AT + 62000)
        assert enqueue(130000, 0) == "limited"
        assert enqueue(130000, 1) == "queued"
        assert repair.claim(db, AT + 131000) is None
        assert item.value["status"] == "skipped"
        assert enqueue(205000, 2) == "limited"


@pytest.mark.parametrize(
    "field", ["provider_symbol", "environment", "account_scope", "source", "channel"]
)
def test_session_binding_is_exact(field):
    from alerts.capabilities.context import CapabilityError
    from alerts.trading.candle_quality import verify_session_identity

    from scripts.shadow_oms_candle_quality import december_profile

    identity = dict(
        source="mt4",
        channel="dukascopy",
        environment="demo",
        provider_symbol="EURUSD",
        account_scope="sha256:" + "1" * 64,
        basis="bid",
    )
    profile = december_profile(identity, "EURUSD")
    verify_session_identity(profile, identity)
    with pytest.raises(CapabilityError, match="不一致"):
        verify_session_identity(profile, {**identity, field: "other"})
    with pytest.raises(ValueError):
        december_profile({**identity, "environment": "live"}, "EURUSD")
