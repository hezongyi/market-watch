import json
from datetime import UTC, datetime

from alerts import api, build_info, runtime_health
from alerts.storage import Preference


def test_build_contract_does_not_trust_runtime_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("MW_BUILD_INFO", json.dumps({"source_sha": "f" * 40}))
    monkeypatch.setattr(build_info, "files", lambda _: tmp_path)
    assert build_info.read() == dict(source_sha=None, source_tag=None, dirty=None, built_at=None)
    (tmp_path / "_build_info.json").write_text("broken")
    assert build_info.read()["source_sha"] is None
    value = dict(source_sha="a" * 40, source_tag="v2.0.20", dirty=False,
                 built_at=datetime.now(UTC).isoformat(), secret="must-not-escape")
    (tmp_path / "_build_info.json").write_text(json.dumps(value))
    assert build_info.read() == {key: value[key] for key in ("source_sha", "source_tag", "dirty", "built_at")}
    assert build_info.version(build_info.read()) == "v2.0.20"
    value["dirty"] = True
    assert build_info.normalize(value)["source_tag"] is None
    assert build_info.version(build_info.normalize(value)) == "a" * 12 + "+dirty"
    value.update(dirty=None, built_at="2026-12-06T12:00:00+08:00")
    assert build_info.normalize(value)["built_at"] is None
    assert build_info.normalize(value)["source_tag"] is None


def test_api_and_each_role_report_their_own_artifacts_and_keep_old_records_unknown(database, monkeypatch):
    first = dict(source_sha="a" * 40, source_tag=None, dirty=False, built_at=None)
    second = dict(first, source_sha="b" * 40)
    monkeypatch.setattr(build_info, "read", lambda: first)
    progress = runtime_health.Progress("market", "pricing", "old")
    progress.claim()
    monkeypatch.setattr(build_info, "read", lambda: second)
    progress.record()
    with database.begin() as db:
        row = db.get(Preference, runtime_health.key("pricing"))
        assert row.value["build"] == first
        row.value = {key: value for key, value in row.value.items() if key != "build"}
    health = api.health()
    assert health["build"] == second
    assert health["version"] == "b" * 12
    assert "build" not in next(row for row in health["market_runtime"] if row["role"] == "pricing")


def test_trading_role_keeps_its_own_build_and_is_visible_only_when_enabled(database, monkeypatch):
    from alerts.config import settings

    worker_build = dict(source_sha="c" * 40, source_tag=None, dirty=False, built_at=None)
    api_build = dict(worker_build, source_sha="d" * 40)
    monkeypatch.setattr(build_info, "read", lambda: worker_build)
    reporter = runtime_health.Progress("trading", "trading_management", "trading-fixture")
    reporter.claim()
    monkeypatch.setattr(build_info, "read", lambda: api_build)
    reporter.record()
    monkeypatch.setattr(settings, "trading_runtime_enabled", True)
    health = api.health()
    assert health["build"] == api_build
    assert health["trading_runtime"][0]["role"] == "trading_management"
    assert health["trading_runtime"][0]["build"] == worker_build
    with database.begin() as db:
        row = db.get(Preference, runtime_health.key("trading_management"))
        row.value = {key: value for key, value in row.value.items() if key != "build"}
    assert "build" not in api.health()["trading_runtime"][0]
    monkeypatch.setattr(settings, "trading_runtime_enabled", False)
    assert api.health()["trading_runtime"] == []
