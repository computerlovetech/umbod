from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.support.rest_metrics import InMemoryRestMetricsRecorder, REQUEST_COUNT_METRIC
from umbod.config import AppConfig
from umbod.rest.main import create_app

@pytest.fixture
def admin_settings() -> AppConfig:
    return AppConfig(
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        oidc={"issuer_url": " Exact Issuer "},
        mcp={"permission_group_claim": "filesystem_groups"},
    )


@pytest.fixture
def admin_client(admin_settings: AppConfig) -> Iterator[TestClient]:
    with TestClient(create_app(admin_settings), raise_server_exceptions=False) as client:
        yield client


def test_admin_openapi_exposes_filesystem_namespaces(admin_client: TestClient) -> None:
    schema = admin_client.get("/api/admin/openapi.json").json()
    paths = schema["paths"]
    models = schema["components"]["schemas"]
    create = paths["/filesystem/namespaces"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    save = paths["/filesystem/namespaces/{namespace_id}"]["put"]["requestBody"]["content"]["application/json"]["schema"]
    for request in [create, *save["anyOf"]]:
        model = models[request["$ref"].split("/")[-1]]
        assert model["additionalProperties"] is False
        assert "groups" not in model["properties"]


def test_nested_admin_filesystem_records_the_canonical_route_template(
    admin_settings: AppConfig, monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = InMemoryRestMetricsRecorder()
    monkeypatch.setattr("umbod.rest.main.create_rest_metrics_recorder", lambda: recorder)

    with TestClient(create_app(admin_settings)) as client:
        response = client.request(
            "PUT", f"/api/admin/filesystem/namespaces/{uuid4()}",
            json={},
        )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "filesystem_policy_invalid"
    assert [sample.labels for sample in recorder.metric_samples() if sample.name == REQUEST_COUNT_METRIC] == [{
        "method": "PUT", "route": "/admin/filesystem/namespaces/{namespace_id}", "status_class": "4xx",
    }]
