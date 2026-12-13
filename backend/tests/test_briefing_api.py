"""Historical briefing reads remain available; generation and edits are retired."""

import uuid

from alerts import api
from fastapi.testclient import TestClient
from test_chart_alert_api import login


def test_briefing_generation_and_plan_edits_are_retired(database, monkeypatch):
    with TestClient(api.app) as client:
        assert client.get("/api/briefings/plan").status_code == 401
        login(client, monkeypatch)
        plan = client.get("/api/briefings/plan")
        assert plan.status_code == 200
        assert plan.json()["enabled"] is False
        assert client.get("/api/briefings/reports").json()["items"] == []
        assert client.post(
            "/api/briefings/plan",
            json={"enabled": True, "group_ids": ["fx"], "revision": 1},
        ).status_code == 410
        assert client.post(
            "/api/briefings/preview", json={"request_id": str(uuid.uuid4())}
        ).status_code == 410
        assert client.get("/api/briefings/reports/" + str(uuid.uuid4())).status_code == 404
        assert client.get("/api/briefings/reports?limit=100").status_code == 422
        assert client.get("/api/briefings/reports?before=invalid").status_code == 422
