from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.support.rest_metrics import InMemoryRestMetricsRecorder, REQUEST_COUNT_METRIC
from umbod.config import AppConfig
from umbod.rest.main import create_app

@pytest.fixture
def admin_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppConfig:
    deployment = tmp_path / "deployment.json"
    deployment.write_text('{"connectors": []}')
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    return AppConfig(
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        oidc={"issuer_url": " Exact Issuer "},
        mcp={"permission_group_claim": "filesystem_groups"},
    )


@pytest.fixture
def admin_client(admin_settings: AppConfig) -> Iterator[TestClient]:
    with TestClient(create_app(admin_settings, []), raise_server_exceptions=False) as client:
        yield client


def test_admin_openapi_exposes_filesystem_namespaces(admin_client: TestClient) -> None:
    schema = admin_client.get("/api/admin/openapi.json").json()
    assert "/filesystem/namespaces" in schema["paths"]


def test_nested_admin_filesystem_records_the_canonical_route_template(
    admin_settings: AppConfig, monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = InMemoryRestMetricsRecorder()
    monkeypatch.setattr("umbod.rest.main.create_rest_metrics_recorder", lambda: recorder)

    with TestClient(create_app(admin_settings, [])) as client:
        response = client.request(
            "DELETE", f"/api/admin/filesystem/namespaces/{uuid4()}",
            json={"expected_revision": 1, "expected_root_revision": 1},
        )

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "filesystem_namespace_not_found"
    assert [sample.labels for sample in recorder.metric_samples() if sample.name == REQUEST_COUNT_METRIC] == [{
        "method": "DELETE", "route": "/admin/filesystem/namespaces/{namespace_id}", "status_class": "4xx",
    }]
