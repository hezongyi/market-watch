from bisect import bisect_right

import pytest
from alerts import api as api_module
from alerts import storage
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# Run 53152083026 reached the end of history and price alerts at about
# 13 and 27 minutes. Keep each module together, including parametrized cases.
CI_BOUNDARIES = ("test_i", "test_pricing")


def pytest_addoption(parser):
    parser.addoption("--ci-shard", type=int, choices=range(1, len(CI_BOUNDARIES) + 2))


def pytest_collection_modifyitems(config, items):
    shard = config.getoption("--ci-shard")
    if shard is None:
        return
    selected, deselected = [], []
    for item in items:
        owner = 1 + bisect_right(CI_BOUNDARIES, item.path.name)
        (selected if owner == shard else deselected).append(item)
    config.hook.pytest_deselected(items=deselected)
    items[:] = selected


@pytest.fixture
def database(monkeypatch, request):
    monkeypatch.setattr(storage.settings, "fx_source", "dukascopy")
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    storage.bootstrap(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    # Most contracts exercise existing, explicitly enabled legacy instruments.
    # Production bootstrap now seeds them off; bootstrap-default tests use a
    # separate fresh engine instead of inheriting this compatibility fixture.
    with factory.begin() as db:
        for key in ("EURUSD", "XAUUSD", "BTCUSDT"):
            db.get(storage.Instrument, key).enabled = True
        if db.get(storage.Preference, "oms.minimum_workflow_format") is None:
            db.add(storage.Preference(key="oms.minimum_workflow_format", value={"minimum": 1}))
    monkeypatch.setattr(storage, "Session", factory)
    if request.module.__name__.split(".")[-1].startswith(("test_trading", "test_equity_risk")):
        trading_heartbeats(factory)
    monkeypatch.setattr(api_module, "bootstrap", lambda: None)
    from alerts import provider_chart

    monkeypatch.setattr(provider_chart, "warm_clients", lambda: None)
    from alerts import provider_transport
    monkeypatch.setattr(provider_transport, "start", lambda _: None)
    from alerts import provider_service
    monkeypatch.setattr(provider_service, "start", lambda: None)
    monkeypatch.setattr(provider_service, "stop", lambda: None)
    yield factory
    engine.dispose()


def trading_heartbeats(factory):
    from alerts import runtime_health as health

    with factory.begin() as db:
        at = storage.now_ms()
        for role in getattr(health, "TRADING_ROLES", ("trading_management",)):
            db.add(storage.Preference(key=health.key(role), value=dict(
                role=role, state="idle", checked_at=at, last_success_at=at, stale_after_ms=15000, watermark={"workflow":2})))
