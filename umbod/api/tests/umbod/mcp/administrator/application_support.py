from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import jwt
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from starlette.applications import Starlette

from tests.support.local_mcp_oauth import local_session
from tests.mcp_telemetry_fixtures import (
    RecordingApplicationMetricsRecorder,
    RecordingAuditSink,
    RecordingMetricsServerFactory,
)
from umbod.config.identity_policy import application_identities
from umbod.config import AppConfig
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.hosting.servers.administrator import build_administrator_app
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from umbod.logging import create_application_failure_signal
from umbod.mcp.logging import McpAuditRecorder
from umbod.mcp.logging.invocation.formatting import (
    StructuredMcpToolInvocationLogFormatter,
)
from umbod.mcp.logging.invocation.sink import InMemoryMcpToolInvocationLogSink
from umbod.mcp.telemetry import McpTelemetryDependencies


def application_settings(
    *, administrator: bool = True, enabled: bool = True
) -> AppConfig:
    token = jwt.encode(
        {
            "sub": "caller",
            "email": "caller@example.test",
            "groups": ["administrators"] if administrator else ["engineering"],
        },
        key="",
        algorithm="none",
    )
    return AppConfig(
        connector_store={"type": "inmemory"},
        mcp={
            "auth_mode": "single_test_user",
            "test_bearer_token": token,
            "metrics_enabled": True,
        },
        mcp_administrator={
            "hosting": "separate",
            "base_url": "https://administrator.example.test",
        },
        endpoints={"mcp_base_url": "http://public.example.test"},
        admin_authentication={
            "membership_claim": "groups",
            "required_membership": "administrators",
            "simulated_admin": administrator,
        },
        feature_toggles={"mcp_administrator_enabled": enabled},
        connector_security={
            "configuration_secret": "test-administrator-configuration-secret"
        },
    )


@pytest.fixture
def telemetry() -> McpTelemetryDependencies:
    return new_telemetry()


def new_telemetry() -> McpTelemetryDependencies:
    failures = create_application_failure_signal()
    return McpTelemetryDependencies(
        audit_recorder=McpAuditRecorder(
            RecordingAuditSink(), "administrator", failures
        ),
        metrics_recorder=RecordingApplicationMetricsRecorder(),
        invocation_log_sink=InMemoryMcpToolInvocationLogSink(
            StructuredMcpToolInvocationLogFormatter()
        ),
        metrics_server_factory=RecordingMetricsServerFactory(),
        application_failures=failures,
    )


@asynccontextmanager
async def application(
    settings: AppConfig,
    telemetry: McpTelemetryDependencies,
    *,
    provision: Callable[[Database], Awaitable[None]] | None = None,
    provision_before_readiness: Callable[[Database], Awaitable[None]] | None = None,
    shared_persistence: PersistenceRuntime | None = None,
) -> AsyncIterator[Starlette]:
    persistence = (
        shared_persistence
        if shared_persistence is not None
        else ConfiguredPersistenceRuntimeProvider(settings.connector_store).create()
    )
    try:
        if provision_before_readiness is not None:
            await provision_before_readiness(persistence.database)
        if provision is not None:
            await persistence.readiness.ensure_ready()
            await provision(persistence.database)
        app = await build_administrator_app(
            settings, persistence, telemetry=telemetry, api_base_url="", registry=application_identities(settings).registry
        )
        async with app.router.lifespan_context(app):
            yield app
        await persistence.readiness.ensure_ready()
    finally:
        if shared_persistence is None:
            await persistence.shutdown()


async def local_transport(app: Starlette, settings: AppConfig) -> StreamableHttpTransport:
    return transport(app, await local_session(app, settings.mcp_administrator.base_url))


def transport(app: Starlette, token: str) -> StreamableHttpTransport:
    def create_http_client(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **kwargs)

    return StreamableHttpTransport(
        "https://administrator.example.test/mcp",
        headers={"Authorization": f"Bearer {token}"},
        httpx_client_factory=create_http_client,
    )


@asynccontextmanager
async def administrator_client(
    telemetry: McpTelemetryDependencies,
) -> AsyncIterator[Client[Any]]:
    settings = application_settings()
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        yield client


def request_branches(schema: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        branch
        for operation in schema["properties"]["request"]["oneOf"]
        for branch in operation.get("oneOf", [operation])
    ]
