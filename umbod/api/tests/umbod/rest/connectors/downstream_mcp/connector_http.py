from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from umbod.core.connectors.downstream_mcp.models import (
    DiscoveredServerIcon,
)
from umbod.core.connectors.downstream_mcp.probe import (
    DiscoveredCapabilities,
    DiscoveredCapabilityTool,
    DownstreamConnectorValidationFailed,
    DownstreamConnectorValidationResult,
    DownstreamConnectorValidationSucceeded,
    ProbeCapabilities,
    ProbeFailed,
    ScriptedDownstreamMcpProbe,
)
from umbod.rest.connectors.configuration_dependencies import (
    ProbeFactory,
    get_configuration_probe_factory,
)
from umbod.rest.connectors.downstream_mcp.dependencies import (
    get_downstream_connector_probe,
)
from umbod.rest.main import create_app
from umbod.rest.settings import APISettings


@pytest.fixture(autouse=True)
def connector_availability(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "connector-availability.json"
    path.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(path))


def scripted_probe(
    results: Sequence[DownstreamConnectorValidationResult],
    canonical_endpoint_url: str,
    capabilities: DiscoveredCapabilities,
) -> ScriptedDownstreamMcpProbe:
    return ScriptedDownstreamMcpProbe(
        tuple(
            (
                ProbeFailed(code=result.code)
                if isinstance(result, DownstreamConnectorValidationFailed)
                else ProbeCapabilities(
                    capabilities=capabilities, endpoint_url=canonical_endpoint_url
                )
                for result in results
            )
        )
    )


def downstream_client(
    admin: bool = True,
    validation_results: Sequence[DownstreamConnectorValidationResult] = (
        DownstreamConnectorValidationSucceeded(),
    )
    * 20,
    canonical_endpoint_url: str = "https://example.test/mcp",
    capabilities: DiscoveredCapabilities = DiscoveredCapabilities(tools=()),
) -> TestClient:
    settings = APISettings(
        runtime={"profile": "local", "auth": "dev"},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": admin},
        rest={"metrics_enabled": False},
    )
    app = create_app(settings=settings, connector_registrations=[])
    install_probe(
        app, scripted_probe(validation_results, canonical_endpoint_url, capabilities)
    )
    return TestClient(app, base_url=settings.endpoints.site_base_url)


def install_probe(app: FastAPI, probe: ScriptedDownstreamMcpProbe) -> None:
    def probe_override() -> ScriptedDownstreamMcpProbe:
        return probe

    def probe_factory() -> ProbeFactory:
        return lambda _stores: nullcontext(probe)

    admin_app = cast(
        FastAPI, next(route.app for route in app.routes if route.path == "/api/admin")
    )
    admin_app.dependency_overrides[get_downstream_connector_probe] = probe_override
    admin_app.dependency_overrides[get_configuration_probe_factory] = probe_factory


def connector_payload(token: str = "secret") -> dict[str, Any]:
    return {
        "metadata": {
            "display_name": "Alpha",
            "capability_description": "Manage downstream tools",
            "public_path": "/mcp/proxies/alpha",
        },
        "configuration": {
            "endpoint_url": "https://example.test/mcp",
            "auth_mode": "static_bearer",
            "bearer_token": token,
        },
    }


def echo_catalog(
    server_icons: tuple[DiscoveredServerIcon, ...] = (),
) -> DiscoveredCapabilities:
    return DiscoveredCapabilities(
        tools=(
            DiscoveredCapabilityTool(
                name="echo",
                title="Echo",
                description="Echo",
                input_schema={"type": "object"},
            ),
        ),
        server_icons=server_icons,
    )


def downstream_client_with_tool(
    server_icons: tuple[DiscoveredServerIcon, ...] = (),
) -> tuple[TestClient, str]:
    client = downstream_client(capabilities=echo_catalog(server_icons))
    connector_id = client.post(
        "/api/admin/connectors/mcp", json=connector_payload()
    ).json()["connector_id"]
    return (client, connector_id)
