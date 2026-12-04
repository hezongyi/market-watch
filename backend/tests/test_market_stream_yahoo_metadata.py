"""Subscription registration must not refresh already maintained Yahoo identity."""

import pytest
from alerts import provider_yahoo as yahoo
from alerts import storage, yahoo_catalog
from alerts.chart_query import DataQuery
from alerts.config import settings
from alerts.market_stream_api import Subscription, resolve
from alerts.query_errors import QueryError


def details():
    return yahoo._metadata({"symbol": "CL=F", "quoteType": "FUTURE", "exchange": "NYM",
                            "exchangeTimezoneName": "America/New_York"})


def subscription(ident, kind):
    return Subscription(client="page", listener="watchlist", generation=1, kind=kind,
                        query=DataQuery(instrument=ident, series_kind="provider", timeframe="M5"))


@pytest.mark.parametrize("kind", ["quotes", "bars"])
def test_expired_maintained_yahoo_subscription_does_not_contact_supplier(database, monkeypatch, kind):
    monkeypatch.setattr(settings, "yahoo_enabled", True)
    ident = yahoo_catalog._store(details())
    with database.begin() as db:
        row = db.get(storage.MarketCatalog, ident)
        row.metadata_json = {**row.metadata_json, "metadata_observed_at": 0}

    def unavailable(*args, **kwargs):
        raise TimeoutError("Yahoo metadata supplier unavailable")

    monkeypatch.setattr(yahoo, "metadata", unavailable)
    identity, query = resolve(subscription(ident, kind))
    assert identity["metadata"]["symbol"] == "CL=F"
    assert identity["metadata"]["adjustment"] == "supplier"
    assert identity["metadata"]["timezone"] == "America/New_York"
    assert query["instrument"] == ident
    with database.begin() as db:
        assert db.get(storage.MarketCatalog, ident).metadata_json["metadata_observed_at"] == 0


@pytest.mark.parametrize("kind", ["quotes", "bars"])
def test_cold_yahoo_subscription_still_validates_supplier_metadata(database, monkeypatch, kind):
    monkeypatch.setattr(settings, "yahoo_enabled", True)
    yahoo_catalog.seed()
    ident = yahoo.stable_id("CL=F")
    calls = []
    monkeypatch.setattr(yahoo, "metadata", lambda symbol, **kwargs: calls.append(symbol) or details())
    identity, _ = resolve(subscription(ident, kind))
    assert calls == ["CL=F"]
    assert identity["metadata"]["adjustment"] == "supplier"
    with database.begin() as db:
        assert db.get(storage.MarketCatalog, ident).metadata_json["metadata_observed_at"] > 0


def test_cold_yahoo_subscription_timeout_is_retryable_http_failure(database, monkeypatch):
    from alerts.api import app, authenticated
    from fastapi.testclient import TestClient

    monkeypatch.setattr(settings, "yahoo_enabled", True)
    yahoo_catalog.seed()

    def unavailable(*args, **kwargs):
        raise TimeoutError("Yahoo metadata supplier unavailable")

    monkeypatch.setattr(yahoo, "metadata", unavailable)
    app.dependency_overrides[authenticated] = lambda: None
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.post("/api/charts/stream/subscribe",
                                   json=subscription(yahoo.stable_id("CL=F"), "quotes").model_dump())
        assert response.status_code == 503
        assert response.json()["detail"]["retryable"] is True
    finally:
        app.dependency_overrides.pop(authenticated, None)


@pytest.mark.parametrize("case,status", [("disabled", 422), ("unknown", 404), ("unavailable", 404)])
def test_yahoo_subscription_preserves_catalog_rejections(database, monkeypatch, case, status):
    monkeypatch.setattr(settings, "yahoo_enabled", case != "disabled")
    ident = yahoo.stable_id("CL=F")
    if case != "unknown":
        yahoo_catalog._store(details())
    if case == "unavailable":
        with database.begin() as db:
            db.get(storage.MarketCatalog, ident).available = False
    monkeypatch.setattr(yahoo, "metadata", lambda *a, **kw: pytest.fail("invalid identity contacted supplier"))
    with pytest.raises(QueryError) as caught:
        resolve(subscription(ident, "quotes"))
    assert caught.value.status_code == status
