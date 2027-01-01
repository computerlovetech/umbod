from collections.abc import Iterator
from contextlib import nullcontext
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.support.admin_applications import admin_application
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from umbod.core.connectors.downstream_mcp.connection import (
    DownstreamMcpConnectionConfiguration,
)
from umbod.core.connectors.downstream_mcp.probe import DownstreamMcpProbe, ProbeResult
from umbod.rest.connectors.configuration_dependencies import (
    ProbeFactory,
    get_configuration_probe_factory,
)
from umbod.rest.connectors.downstream_mcp.dependencies import (
    get_downstream_connector_probe,
)
from umbod.rest.main import create_app
from umbod.rest.settings import APISettings


class ForbiddenProbe:
    async def probe(
        self, configuration: DownstreamMcpConnectionConfiguration
    ) -> ProbeResult:
        raise AssertionError("Personal creation must not probe")


def create_catalogue_settings(
    enabled: bool
) -> APISettings:
    return APISettings(
        runtime={"profile": "local", "auth": "simulation"},
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        personal_connections={
            "enabled": enabled,
            "identity_namespace": "test:catalogue",
        },
    )


@pytest.fixture
def client(
    request: pytest.FixtureRequest
) -> TestClient:
    settings = create_catalogue_settings(
        getattr(request, "param", True)
    )
    app = create_app(settings=settings)
    forbid_probe(
        cast(
            FastAPI,
            next(route.app for route in app.routes if route.path == "/api/admin"),
        )
    )
    return TestClient(app, base_url=settings.endpoints.site_base_url)


@pytest.fixture
def validation_client(
    downstream_routes: FastApiTestApplicationFactory,
) -> Iterator[TestClient]:
    catalogue_settings = create_catalogue_settings(True)
    admin = downstream_routes.create()
    forbid_probe(admin)
    with TestClient(admin_application(admin, catalogue_settings)) as transport:
        yield transport


def forbid_probe(admin: FastAPI) -> None:
    def probe() -> DownstreamMcpProbe:
        return ForbiddenProbe()

    def probe_factory() -> ProbeFactory:
        return lambda _stores: nullcontext(probe())

    admin.dependency_overrides[get_downstream_connector_probe] = probe
    admin.dependency_overrides[get_configuration_probe_factory] = probe_factory


def payload() -> dict[str, Any]:
    return {
        "metadata": {
            "display_name": "Personal",
            "capability_description": "Personal connector capabilities",
            "public_path": "/mcp/proxies/personal",
        },
        "configuration": {"endpoint_url": "https://personal.example/mcp"},
    }
