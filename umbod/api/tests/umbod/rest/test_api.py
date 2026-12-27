import pytest
from fastapi.testclient import TestClient

from tests.umbod.rest.connectors.downstream_mcp.connector_http import connector_payload, downstream_client
from umbod.config import AppConfig
from umbod.rest.main import create_app


@pytest.fixture(autouse=True)
def server_root_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "persistent-route-acceptance-test-root")


def test_health_endpoint() -> None:
    settings = AppConfig(rest={"metrics_enabled": False}, connector_store={"type": "inmemory"})
    with TestClient(create_app(settings=settings)) as client:
        response = client.get("/system/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "umbod-api"}


def test_connector_configuration_round_trips_through_routes() -> None:
    with downstream_client() as client:
        created = client.post("/api/admin/connectors/mcp", json=connector_payload()).raise_for_status()
        connector_id = created.json()["connector_id"]
        response = client.put(
            f"/api/admin/connectors/downstream_mcp/{connector_id}/configuration",
            json={
                "metadata": {"display_name": "Demo"},
                "configuration": {"auth_mode": "none", "endpoint_url": created.json()["endpoint_url"]},
            },
        )
        configuration = client.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}")

    assert response.status_code == 200
    assert configuration.status_code == 200
    assert configuration.json()["display_name"] == "Demo"
    assert configuration.json()["auth_mode"] == "none"
    assert response.json()["configured_secrets"] == []
