"""Additive role JSON works with real PG14.24, including legacy records."""

import os
import uuid

import pytest
from alerts import build_info, runtime_health, storage
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker


def test_runtime_build_json_roundtrip_with_legacy_record(monkeypatch):
    url = os.environ.get("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("requires an isolated PostgreSQL test database")
    engine = create_engine(url)
    schema = "quality_" + uuid.uuid4().hex
    with engine.begin() as db:
        assert db.scalar(text("SHOW server_version_num")) == "140024"
        # A UUID identifier, never supplied by a caller or production config.
        db.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    try:
        storage.Preference.__table__.create(scoped)
        factory = sessionmaker(scoped, expire_on_commit=False)
        monkeypatch.setattr(storage, "Session", factory)
        old = dict(group="market", role="pricing", boot_id="legacy", started_at=0,
                   checked_at=1, stale_after_ms=15000, state="idle")
        with factory.begin() as db:
            db.add(storage.Preference(key=runtime_health.key("pricing"), value=old))
        with factory.begin() as db:
            legacy = runtime_health.summary(db, ("pricing",), at=20000)[0]
            assert legacy["state"] == "stale" and "build" not in legacy
        artifact = dict(source_sha="a" * 40, source_tag=None, dirty=False, built_at=None)
        monkeypatch.setattr(build_info, "read", lambda: artifact)
        reporter = runtime_health.Progress("market", "pricing", "new")
        reporter.claim()
        reporter.record()
        runtime_health.Progress("market", "pricing", "legacy").record(state="failed")
        with factory.begin() as db:
            row = db.get(storage.Preference, runtime_health.key("pricing"))
            assert row.value["boot_id"] == "new"
            assert row.value["build"] == artifact
            assert row.value["state"] == "idle"
    finally:
        scoped.dispose()
        with engine.begin() as db:
            db.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()
