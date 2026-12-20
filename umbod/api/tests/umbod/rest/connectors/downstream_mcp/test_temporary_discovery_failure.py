from contextlib import nullcontext
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support.admin_applications import admin_application
from umbod.core.connectors.downstream_mcp.probe import (
    DiscoveredCapabilities,
    ProbeCapabilities,
    ProbeFailed,
    ProbeFailureCode,
    ScriptedDownstreamMcpProbe,
)
from umbod.rest.connectors import downstream_mcp_router
from umbod.rest.connectors.configuration import router as configuration_router
from umbod.rest.connectors.configuration_dependencies import ProbeFactory, get_configuration_probe_factory
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_connector_probe
from umbod.rest.connectors.inventory import router as inventory_router
from umbod.rest.settings import APISettings


def _client(probe: ScriptedDownstreamMcpProbe) -> TestClient:
    def probe_factory() -> ProbeFactory:
        return lambda _stores: nullcontext(probe)

    admin = FastAPI()
    admin.include_router(downstream_mcp_router)
    admin.include_router(configuration_router)
    admin.include_router(inventory_router)
    admin.dependency_overrides[get_downstream_connector_probe] = lambda: probe
    admin.dependency_overrides[get_configuration_probe_factory] = probe_factory
    settings = APISettings(
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        rest={"metrics_enabled": False},
    )
    return TestClient(admin_application(admin, settings))


@pytest.mark.parametrize(
    ("code", "retryable"),
    [("unreachable", True), ("invalid_mcp_protocol", False)],
)
def test_create_and_save_reject_failed_discovery_without_automatic_retry(
    code: ProbeFailureCode, retryable: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    availability = tmp_path / "connector-availability.json"
    availability.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability))
    endpoint = "https://example.test/mcp"
    failure = ProbeFailed(code=code)
    success = ProbeCapabilities(capabilities=DiscoveredCapabilities(tools=()), endpoint_url=endpoint)
    probe = ScriptedDownstreamMcpProbe((failure, success, failure))
    payload = {
        "metadata": {
            "display_name": "Alpha",
            "capability_description": "Manage downstream tools",
            "public_path": "/mcp/proxies/alpha",
        },
        "configuration": {"endpoint_url": endpoint, "auth_mode": "none"},
    }
    with _client(probe) as client:
        create_path = "/api/admin/connectors/mcp"
        rejected = client.post(create_path, json=payload)
        assert rejected.status_code == 422
        assert len(probe.commands) == 1
        detail = rejected.json()["detail"]
        assert detail["code"] == code
        assert detail["phase"] == "validation"
        assert detail["retryable"] is retryable

        created = client.post(create_path, json=payload).raise_for_status().json()
        path = f"/api/admin/connectors/downstream_mcp/{created['connector_id']}/configuration"
        replacement = {"endpoint_url": "https://changed.example.test/mcp", "auth_mode": "none"}
        saved = client.put(path, json={"configuration": replacement})
        assert saved.status_code == 422
        assert saved.json() == rejected.json()
        assert len(probe.commands) == 3
        inventory = f"/api/admin/connectors/inventory/downstream_mcp/{created['connector_id']}"
        assert client.get(inventory).raise_for_status().json() == created
