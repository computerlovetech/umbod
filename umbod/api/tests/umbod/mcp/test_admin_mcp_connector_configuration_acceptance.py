from tests.support.capability_operations import activate, invocation_policy
from tests.support.connector_grant_http import patch_connector_grants_async
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.logging import create_application_failure_signal
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal

import httpx2
import jwt
import pytest
import pytest_asyncio
from fastmcp import Client
from umbod.core.connectors.downstream_mcp.probe import (
    DiscoveredCapabilities,
    DiscoveredCapabilityTool,
    ProbeCapabilities,
    ScriptedDownstreamMcpProbe,
)
from umbod.rest.connectors.downstream_mcp.dependencies import get_downstream_connector_probe
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.tools import ToolResult
from starlette.applications import Starlette
from starlette.types import Receive, Scope, Send

from tests.support.admin_applications import admin_application
from tests.support.fastapi_applications import FastApiTestApplicationFactory

from umbod.config import AppConfig, McpConfig
from tests.mcp_fixtures import empty_connector_plugins
from umbod.mcp import public_app
from umbod.mcp.logging import McpAuditRecorder
from umbod.mcp.telemetry import McpTelemetryDependencies
from tests.mcp_telemetry_fixtures import RecordingApplicationMetricsRecorder, RecordingAuditSink, RecordingMetricsServerFactory
from umbod.mcp.logging.invocation.formatting import StructuredMcpToolInvocationLogFormatter
from umbod.mcp.logging.invocation.sink import InMemoryMcpToolInvocationLogSink
from umbod.mcp.metrics import CompletedToolInvocation, InvocationOutcome, InvocationScope
from umbod.infrastructure import AppPersistenceRuntime
from umbod.mcp.context import PublicAppConfig
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.connectors import downstream_mcp_router
from umbod.rest.connectors.capabilities import router as capabilities_router
from umbod.rest.dependencies import DEPENDENCY_FACTORIES_STATE_KEY
from umbod.rest.groups import router as groups_router
from umbod.rest.mcp_permissions.grant_routes import router as group_grant_router
from umbod.rest.settings import APISettings

READ_TOOL = "admin_inspect"
UPSERT_TOOL = "admin_apply"
ADMIN_TOOLS = {"admin_discover", READ_TOOL, UPSERT_TOOL}
READ_OPERATION = "read_connector_configuration"
UPDATE_OPERATION = "update_connector_configuration"
READY_TO_PUBLISH = {"publication_state": "unpublished", "can_publish": True, "diagnostic": "ready"}


def _connector_state(result: ToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    envelope = result.structured_content
    assert set(envelope) == {"result"}
    assert set(envelope["result"]) == {"operation", "result"}
    assert envelope["result"]["operation"] in {READ_OPERATION, UPDATE_OPERATION}
    return envelope["result"]["result"]
ADMINISTRATOR_GROUP = "umbod-administrators"


@dataclass(frozen=True)
class ConnectorReference:
    connector_kind: str
    connector_id: str


@dataclass(frozen=True)
class AdministratorPrincipal:
    email: str
    memberships: tuple[str, ...]


@dataclass
class AdminConnectorConfigurationJourney:
    app: Starlette
    token: str
    connector: ConnectorReference

    def transport(self) -> StreamableHttpTransport:
        asgi_transport = httpx2.ASGITransport(app=self.app)

        def create_http_client(**kwargs: Any) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(transport=asgi_transport, **kwargs)

        return StreamableHttpTransport(
            "http://localhost/mcp",
            headers={"Authorization": f"Bearer {self.token}"},
            httpx_client_factory=create_http_client,
        )

    @asynccontextmanager
    async def client(self) -> AsyncIterator[Client]:
        async with Client(self.transport()) as client:
            yield client


class AdminConnectorConfigurationDsl:
    def __init__(
        self,
        journey: AdminConnectorConfigurationJourney,
        connector: ConnectorReference | None = None,
    ) -> None:
        self._journey = journey
        self._connector = connector or journey.connector

    async def available_tools(self) -> set[str]:
        async with self._journey.client() as client:
            return {tool.name for tool in await client.list_tools()}

    async def read(self) -> ToolResult:
        async with self._journey.client() as client:
            return await client.call_tool(
                READ_TOOL,
                {
                    "request": {
                        "operation": READ_OPERATION,
                        "connector": asdict(self._connector),
                    },
                },
                raise_on_error=False,
            )

    async def upsert_raw(self, desired_state: object) -> ToolResult:
        async with self._journey.client() as client:
            return await client.call_tool(
                UPSERT_TOOL,
                {
                    "request": {
                        "operation": UPDATE_OPERATION,
                        "connector": asdict(self._connector),
                        "desired_state": desired_state,
                    },
                },
                raise_on_error=False,
            )


def administrator() -> AdministratorPrincipal:
    return AdministratorPrincipal("admin@example.test", (ADMINISTRATOR_GROUP,))


def non_administrator() -> AdministratorPrincipal:
    return AdministratorPrincipal("engineer@example.test", ("engineering",))


def principal_without_membership_claim() -> AdministratorPrincipal:
    return AdministratorPrincipal("claimless@example.test", ())


def settings(
    token: str,
    mcp_administrator_enabled: bool,
    *, simulated_admin: bool,
) -> AppConfig:
    return AppConfig(
        connector_store={"type": "inmemory"},
        rest={"metrics_enabled": False},
        mcp=McpConfig(
            metrics_enabled=False,
            auth_mode="single_test_user",
            test_bearer_token=token,
            permission_group_claim="groups",
            downstream_discovery_enabled=False,
        ),
        endpoints={"mcp_base_url": "http://localhost"},
        feature_toggles={"mcp_administrator_enabled": mcp_administrator_enabled},
        admin_authentication={
            "mode": "simulation",
            "simulated_admin": simulated_admin,
            "membership_claim": "groups",
            "required_membership": ADMINISTRATOR_GROUP,
        },
        connector_security={
            "configuration_secret": "acceptance-configuration-secret",
            "approval_state_key": "acceptance-approval-state-key-with-sufficient-entropy",
        },
    )


def token_for(principal: AdministratorPrincipal, include_memberships: bool = True) -> str:
    claims: dict[str, object] = {"sub": principal.email, "email": principal.email}
    if include_memberships:
        claims["groups"] = list(principal.memberships)
    return jwt.encode(claims, key="", algorithm="none")


def inventory_probe() -> ScriptedDownstreamMcpProbe:
    tool = DiscoveredCapabilityTool(
        name="listItems", title="List items", description="List inventory items",
        input_schema={"type": "object"},
    )
    return ScriptedDownstreamMcpProbe((
        ProbeCapabilities(
            capabilities=DiscoveredCapabilities(tools=(tool,)),
            endpoint_url="https://inventory.example.test/mcp",
        ),
    ))


async def create_inventory(
    admin: httpx2.AsyncClient, name: str, mode: Literal["ask", "direct"],
) -> ConnectorReference:
    response = await admin.post(
        "/api/admin/connectors/mcp",
        json={
            "metadata": {
                "display_name": name,
                "capability_description": "Read inventory",
                "public_path": f"/mcp/proxies/{name}",
            },
            "configuration": {
                "endpoint_url": "https://inventory.example.test/mcp",
                "auth_mode": "static_bearer",
                "bearer_token": "acceptance-secret-token",
            },
        },
    )
    assert response.status_code == 201, response.text
    connector = ConnectorReference("downstream_mcp", response.json()["connector_id"])
    activation = await admin.patch(
        f"/api/admin/connectors/downstream_mcp/{connector.connector_id}/capabilities?include=tools",
        json={"operations": [
            activate("tool", "listItems", "enabled"),
            invocation_policy("listItems", mode, 0),
        ]},
    )
    assert activation.status_code == 200
    return connector


async def prepare_connector(admin: httpx2.AsyncClient) -> ConnectorReference:
    connector = await create_inventory(admin, "inventory", "ask")
    description = await admin.patch(
        f"/api/admin/connectors/downstream_mcp/{connector.connector_id}/capabilities?include=description",
        json={"operations": [{"operation": "set_capability_description", "description": "Custom inventory", "expected_revision": 0}]},
    )
    assert description.status_code == 200
    assert (await admin.post("/api/admin/groups", json={"group_id": "engineering"})).status_code == 204
    await patch_connector_grants_async(admin, "engineering", {
            "connectors": [
                {"connector_id": connector.connector_id, "permission_status": "enabled"}
            ],
            "capabilities": [
                {
                    "connector_id": connector.connector_id,
                    "capability_kind": "tool",
                    "capability_key": "listItems",
                    "permission_status": "enabled",
                }
            ],
        })
    return connector


async def prepare_duplicate_connector(admin: httpx2.AsyncClient) -> ConnectorReference:
    return await create_inventory(admin, "second-inventory", "direct")


@dataclass(frozen=True)
class ConnectorIsolationArrangement:
    journey: AdminConnectorConfigurationJourney
    duplicate_capability_connector: ConnectorReference


class AdminConnectorConfigurationJourneyFactory:
    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stack: AsyncExitStack,
        seed_routes: FastApiTestApplicationFactory,
    ) -> None:
        self._tmp_path = tmp_path
        self._monkeypatch = monkeypatch
        self._stack = stack
        self._seed_routes = seed_routes

    def prepare_settings(
        self,
        principal: AdministratorPrincipal,
        include_memberships: bool,
        mcp_administrator_enabled: bool,
    ) -> tuple[AppConfig, str]:
        tmp_path = self._tmp_path
        monkeypatch = self._monkeypatch
        availability_path = tmp_path / f"availability-{principal.email}.json"
        availability_path.write_text('{"connectors": []}', encoding="utf-8")
        monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability_path))
        token = token_for(principal, include_memberships)
        app_settings = settings(
            token, mcp_administrator_enabled,
            simulated_admin=include_memberships and ADMINISTRATOR_GROUP in principal.memberships,
        )
        return app_settings, token

    async def prepare_config(
        self, app_settings: AppConfig, *telemetry_bundles: McpTelemetryDependencies,
    ) -> PublicAppConfig:
        self._monkeypatch.setattr(public_app, "load_connector_plugins", empty_connector_plugins)
        config = await public_app.load_configured_public_app_config(app_settings)
        self._stack.push_async_callback(config.persistence_runtime.shutdown)
        application_runtime = AppPersistenceRuntime(
            database=config.persistence_runtime.database, readiness=config.persistence_runtime.readiness,
        )
        config = replace(
            config, persistence_runtime=application_runtime,
            api_base_url=None,
        )
        if telemetry_bundles:
            config = replace(config, telemetry=telemetry_bundles[0])
        return config

    @asynccontextmanager
    async def admin_client(self, config: PublicAppConfig) -> AsyncIterator[httpx2.AsyncClient]:
        runtime = config.persistence_runtime
        seed_settings = APISettings.model_validate(config.settings.model_dump())
        seed_settings.admin_authentication.simulated_admin = True

        @asynccontextmanager
        async def seed_runtime(settings: APISettings) -> AsyncIterator[dict[str, object]]:
            await runtime.readiness.ensure_ready()
            factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, [])
            yield {DEPENDENCY_FACTORIES_STATE_KEY: factories}

        admin = self._seed_routes.create()
        admin.dependency_overrides[get_downstream_connector_probe] = inventory_probe
        app = admin_application(admin, seed_settings, runtime=seed_runtime)
        async with app.router.lifespan_context(app) as state:
            assert state is not None

            async def seed_app(scope: Scope, receive: Receive, send: Send) -> None:
                await app({**scope, "state": dict(state)}, receive, send)

            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=seed_app), base_url="http://testserver",
            ) as client:
                yield client

    async def __call__(
        self,
        principal: AdministratorPrincipal,
        *telemetry_bundles: McpTelemetryDependencies,
        include_memberships: bool = True,
        mcp_administrator_enabled: bool = True,
        administrator_hosting: Literal['shared', 'separate'] = 'shared',
    ) -> AdminConnectorConfigurationJourney:
        if len(telemetry_bundles) > 1:
            raise TypeError("At most one telemetry bundle may be supplied")
        app_settings, token = self.prepare_settings(
            principal, include_memberships, mcp_administrator_enabled
        )
        app_settings = app_settings.model_copy(update={
            'mcp_administrator': app_settings.mcp_administrator.model_copy(update={
                'hosting': administrator_hosting,
            }),
        })
        config = await self.prepare_config(app_settings, *telemetry_bundles)
        async with self.admin_client(config) as admin:
            connector = await prepare_connector(admin)
        return await self.start(config, token, connector)

    async def isolation(self) -> ConnectorIsolationArrangement:
        app_settings, token = self.prepare_settings(administrator(), True, True)
        app_settings = app_settings.model_copy(update={
            'mcp_administrator': app_settings.mcp_administrator.model_copy(update={
                'hosting': 'shared',
            }),
        })
        config = await self.prepare_config(app_settings)
        async with self.admin_client(config) as admin:
            connector = await prepare_connector(admin)
            duplicate_connector = await prepare_duplicate_connector(admin)
        journey = await self.start(config, token, connector)
        return ConnectorIsolationArrangement(journey, duplicate_connector)

    async def start(
        self,
        config: PublicAppConfig,
        token: str,
        connector: ConnectorReference,
    ) -> AdminConnectorConfigurationJourney:
        try:
            ciphers = ConnectorCiphers.from_settings(config.settings.connector_security)
            context = await public_app.create_runtime_context(
                config,
                downstream_client_factory=await create_configured_downstream_client_factory(
                    config.settings, config.persistence_runtime.database,
                    ciphers=ciphers,
                ),
                ciphers=ciphers,
            )
            app = await public_app.build_starlette_app(context)
        except BaseException:
            await config.persistence_runtime.shutdown()
            raise
        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        stop = asyncio.Event()
        task = asyncio.create_task(own_application_lifespan(app, ready, stop))
        self._stack.push_async_callback(close_application_lifespan, task, stop)
        try:
            await asyncio.shield(ready)
        except BaseException:
            stop.set()
            await task
            if ready.done() and not ready.cancelled():
                ready.exception()
            raise
        return AdminConnectorConfigurationJourney(app, token, connector)


async def own_application_lifespan(
    app: Starlette, ready: asyncio.Future[None], stop: asyncio.Event
) -> None:
    try:
        async with app.router.lifespan_context(app):
            ready.set_result(None)
            await stop.wait()
    except BaseException as error:
        if ready.done():
            raise
        ready.set_exception(error)


async def close_application_lifespan(
    task: asyncio.Task[None], stop: asyncio.Event
) -> None:
    stop.set()
    await task


@pytest.fixture(scope="module")
def seed_routes() -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(
        downstream_mcp_router, capabilities_router, groups_router, group_grant_router,
        reuse_routes=os.environ.get("UMBOD_TEST_DISABLE_ROUTE_REUSE") != "1",
    )


@pytest_asyncio.fixture
async def create_journey(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed_routes: FastApiTestApplicationFactory,
) -> AsyncIterator[AdminConnectorConfigurationJourneyFactory]:
    async with AsyncExitStack() as stack:
        yield AdminConnectorConfigurationJourneyFactory(tmp_path, monkeypatch, stack, seed_routes)


@pytest.mark.asyncio
async def test_administrator_can_discover_and_read_connector_configuration(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    assert ADMIN_TOOLS <= await configuration.available_tools()
    result = await configuration.read()
    assert result.is_error is False
    assert _connector_state(result)["connector"]["connector_kind"] == "downstream_mcp"
    assert _connector_state(result)["capabilities"] == [
        {
            "capability_kind": "tool",
            "capability_key": "listItems",
            "activation_status": "enabled",
            "invocation_policy": {"mode": "ask", "revision": 1},
        }
    ]
    assert _connector_state(result)["capability_description"] == {
        "state": "overridden",
        "revision": 1,
        "description": "Custom inventory",
    }
    assert _connector_state(result)["group_permissions"] == [
        {
            "group_id": "engineering",
            "connector_status": "enabled",
            "capabilities": [
                {
                    "capability_kind": "tool",
                    "capability_key": "listItems",
                    "status": "enabled",
                }
            ],
        }
    ]
    assert "acceptance-secret-token" not in str(_connector_state(result))
    setup = _connector_state(result)["setup"]
    assert setup["credential_configured"] and setup["authentication_type"] == "static_bearer"
    assert set(setup) == {
        "connector", "revision", "credential_configured", "credential_actions",
        "authentication_type", "authorization_mode", "header_type",
    }


@pytest.mark.asyncio
async def test_administrator_read_records_one_internal_log_audit_and_metric(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    invocation_sink = InMemoryMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter())
    audit_sink = RecordingAuditSink()
    metrics = RecordingApplicationMetricsRecorder()
    listeners = RecordingMetricsServerFactory()
    telemetry = McpTelemetryDependencies(create_application_failure_signal(), invocation_sink, McpAuditRecorder(audit_sink, "test", application_failures=create_application_failure_signal()), metrics, listeners)
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator(), telemetry)
    )

    result = await configuration.read()

    assert result.is_error is False
    assert listeners.servers == []
    records = invocation_sink.invocation_records()
    assert len(records) == 1
    assert records[0].attributes["mcp.tool.name"] == READ_TOOL
    assert "mcp.connector.id" not in records[0].attributes
    assert "mcp.connector.name" not in records[0].attributes
    assert "mcp.operation.name" not in records[0].attributes
    invocation_events = [event for event in audit_sink.events if event.activity_type.value == "tool_invocation"]
    assert len(invocation_events) == 1
    assert invocation_events[0].target.tool_name == READ_TOOL
    assert invocation_events[0].target.attributes == {}
    invocations = metrics.invocations
    assert invocations == [
        CompletedToolInvocation(
            scope=InvocationScope.REQUEST,
            connector_name="internal",
            tool_name=READ_TOOL,
            outcome=InvocationOutcome.SUCCESS,
            duration_seconds=max(records[0].attributes["mcp.invocation.duration_ms"] / 1000, 1e-12),
        )
    ]


@pytest.mark.asyncio
async def test_empty_desired_state_is_idempotent_no_op_with_complete_read_back(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    before = await configuration.read()
    first_upsert = await configuration.upsert_raw({"operations": []})
    second_upsert = await configuration.upsert_raw({"operations": []})
    after = await configuration.read()

    assert before.is_error is False
    assert first_upsert.is_error is False
    assert second_upsert.is_error is False
    assert after.is_error is False
    assert {**_connector_state(first_upsert), **READY_TO_PUBLISH, "setup": _connector_state(before)["setup"]} == _connector_state(before)
    assert {**_connector_state(second_upsert), **READY_TO_PUBLISH, "setup": _connector_state(before)["setup"]} == _connector_state(before)
    assert _connector_state(after) == _connector_state(before)


@pytest.mark.asyncio
async def test_partial_activation_upsert_preserves_omitted_state_and_connector_scope(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    arrangement = await create_journey.isolation()
    configuration = AdminConnectorConfigurationDsl(arrangement.journey)
    duplicate_configuration = AdminConnectorConfigurationDsl(
        arrangement.journey, arrangement.duplicate_capability_connector
    )
    before = await configuration.read()
    result = await configuration.upsert_raw(
        {
            "operations": [
                {
                    "operation": "set_capability_activation",
                    "capability_kind": "tool",
                    "capability_key": "listItems",
                    "activation_status": "disabled",
                }
            ]
        }
    )
    duplicate = await duplicate_configuration.read()

    assert before.is_error is False
    assert result.is_error is False
    assert _connector_state(result)["capabilities"] == [
        {
            **_connector_state(before)["capabilities"][0],
            "activation_status": "disabled",
        }
    ]
    assert _connector_state(result)["capability_description"] == _connector_state(before)[
        "capability_description"
    ]
    assert _connector_state(result)["group_permissions"] == _connector_state(before)[
        "group_permissions"
    ]
    assert duplicate.is_error is False
    assert _connector_state(duplicate)["capabilities"][0]["capability_key"] == "listItems"
    assert _connector_state(duplicate)["capabilities"][0]["activation_status"] == "enabled"


@pytest.mark.asyncio
async def test_invocation_mode_upsert_preserves_omitted_state_and_idempotent_revision(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    before = await configuration.read()
    changed = await configuration.upsert_raw(
        {
            "operations": [
                {
                    "operation": "set_capability_invocation_policy",
                    "capability_kind": "tool",
                    "capability_key": "listItems",
                    "mode": "direct",
                    "expected_revision": 1,
                }
            ]
        }
    )
    unchanged = await configuration.upsert_raw(
        {
            "operations": [
                {
                    "operation": "set_capability_invocation_policy",
                    "capability_kind": "tool",
                    "capability_key": "listItems",
                    "mode": "direct",
                    "expected_revision": 2,
                }
            ]
        }
    )

    assert before.is_error is False
    assert changed.is_error is False
    assert _connector_state(changed)["capabilities"] == [
        {
            **_connector_state(before)["capabilities"][0],
            "invocation_policy": {"mode": "direct", "revision": 2},
        }
    ]
    assert _connector_state(changed)["capability_description"] == _connector_state(before)[
        "capability_description"
    ]
    assert _connector_state(changed)["group_permissions"] == _connector_state(before)[
        "group_permissions"
    ]
    assert unchanged.is_error is False
    assert _connector_state(unchanged) == _connector_state(changed)


@pytest.mark.asyncio
async def test_description_override_upsert_preserves_omitted_state_and_is_idempotent(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    before = await configuration.read()
    changed = await configuration.upsert_raw(
        {
            "operations": [{
                "operation": "set_capability_description",
                "description": "Updated inventory description",
                "expected_revision": 1,
            }]
        }
    )
    unchanged = await configuration.upsert_raw(
        {
            "operations": [{
                "operation": "set_capability_description",
                "description": "Updated inventory description",
                "expected_revision": 2,
            }]
        }
    )

    assert changed.is_error is False
    assert _connector_state(changed)["capability_description"] == {
        "state": "overridden",
        "revision": 2,
        "description": "Updated inventory description",
    }
    assert _connector_state(changed)["capabilities"] == _connector_state(before)["capabilities"]
    assert _connector_state(changed)["group_permissions"] == _connector_state(before)[
        "group_permissions"
    ]
    assert unchanged.is_error is False
    assert _connector_state(unchanged) == _connector_state(changed)


@pytest.mark.asyncio
async def test_restore_system_description_returns_complete_state_and_is_idempotent(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    before = await configuration.read()
    restored = await configuration.upsert_raw(
        {
            "operations": [{
                "operation": "use_system_capability_description",
                "expected_revision": 1,
            }]
        }
    )
    unchanged = await configuration.upsert_raw(
        {
            "operations": [{
                "operation": "use_system_capability_description",
                "expected_revision": 2,
            }]
        }
    )

    assert restored.is_error is False
    assert _connector_state(restored)["capability_description"] == {
        "state": "system",
        "revision": 2,
    }
    assert _connector_state(restored)["capabilities"] == _connector_state(before)["capabilities"]
    assert _connector_state(restored)["group_permissions"] == _connector_state(before)[
        "group_permissions"
    ]
    assert unchanged.is_error is False
    assert _connector_state(unchanged) == _connector_state(restored)


@pytest.mark.asyncio
async def test_partial_group_permission_upsert_supports_connector_and_capability_grants(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    before = await configuration.read()
    disabled = await configuration.upsert_raw(
        {
            "operations": [
                {
                    "operation": "update_group_permissions",
                    "group_id": "engineering",
                    "connector_status": "disabled",
                    "capabilities": [
                        {
                            "capability_kind": "tool",
                            "capability_key": "listItems",
                            "status": "disabled",
                        }
                    ],
                }
            ]
        }
    )
    capability_granted = await configuration.upsert_raw(
        {
            "operations": [
                {
                    "operation": "update_group_permissions",
                    "group_id": "engineering",
                    "capabilities": [
                        {
                            "capability_kind": "tool",
                            "capability_key": "listItems",
                            "status": "enabled",
                        }
                    ],
                }
            ]
        }
    )
    connector_granted = await configuration.upsert_raw(
        {
            "operations": [
                {
                    "operation": "update_group_permissions",
                    "group_id": "engineering",
                    "connector_status": "enabled",
                }
            ]
        }
    )
    after = await configuration.read()

    assert before.is_error is False
    assert disabled.is_error is False
    assert _connector_state(disabled)["group_permissions"] == [
        {
            "group_id": "engineering",
            "connector_status": "disabled",
            "capabilities": [
                {
                    "capability_kind": "tool",
                    "capability_key": "listItems",
                    "status": "disabled",
                }
            ],
        }
    ]
    assert _connector_state(disabled)["capabilities"] == _connector_state(before)["capabilities"]
    assert _connector_state(disabled)["capability_description"] == _connector_state(before)[
        "capability_description"
    ]
    assert _connector_state(capability_granted)["group_permissions"][0] == {
        "group_id": "engineering",
        "connector_status": "disabled",
        "capabilities": [
            {
                "capability_kind": "tool",
                "capability_key": "listItems",
                "status": "enabled",
            }
        ],
    }
    assert {**_connector_state(connector_granted), **READY_TO_PUBLISH, "setup": _connector_state(before)["setup"]} == _connector_state(before)
    assert _connector_state(after) == _connector_state(before)


@pytest.mark.asyncio
async def test_unknown_permission_target_is_rejected_before_any_write(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    before = await configuration.read()
    result = await configuration.upsert_raw(
        {
            "operations": [
                {
                    "operation": "update_group_permissions",
                    "group_id": "engineering",
                    "connector_status": "disabled",
                    "capabilities": [
                        {
                            "capability_kind": "tool",
                            "capability_key": "missingTool",
                            "status": "enabled",
                        }
                    ],
                }
            ]
        }
    )
    after = await configuration.read()

    assert result.is_error is True
    assert result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "capability_not_found"
    assert "missingTool" not in str(result)
    assert _connector_state(after) == _connector_state(before)


@pytest.mark.asyncio
async def test_stale_description_revision_reports_conflict_without_write(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    before = await configuration.read()
    result = await configuration.upsert_raw(
        {
            "operations": [{
                "operation": "set_capability_description",
                "description": "Rejected stale description",
                "expected_revision": 0,
            }]
        }
    )
    after = await configuration.read()

    assert result.is_error is True
    assert result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "revision_conflict"
    assert result.meta["computerlove.tech/umbod"]["guidance"]["recovery"]["retry"] == "inspect_before_retry"
    assert _connector_state(after) == _connector_state(before)


@pytest.mark.asyncio
async def test_unknown_activation_targets_are_rejected_before_any_write(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    journey = await create_journey(administrator())
    configuration = AdminConnectorConfigurationDsl(journey)
    before = await configuration.read()
    unknown_capability = await configuration.upsert_raw(
        {
            "operations": [
                {
                    "operation": "set_capability_activation",
                    "capability_kind": "tool",
                    "capability_key": "missingTool",
                    "activation_status": "disabled",
                },
                {
                    "operation": "set_capability_activation",
                    "capability_kind": "tool",
                    "capability_key": "listItems",
                    "activation_status": "disabled",
                },
            ]
        }
    )
    after = await configuration.read()
    unknown_connector = AdminConnectorConfigurationDsl(
        journey, ConnectorReference("downstream_mcp", "unknown-connector")
    )
    unknown_connector_result = await unknown_connector.upsert_raw(
        {
            "operations": [
                {
                    "operation": "set_capability_activation",
                    "capability_kind": "tool",
                    "capability_key": "listItems",
                    "activation_status": "disabled",
                }
            ]
        }
    )

    assert unknown_capability.is_error is True
    assert unknown_capability.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "capability_not_found"
    assert "missingTool" not in str(unknown_capability)
    assert _connector_state(after) == _connector_state(before)
    assert unknown_connector_result.is_error is True
    assert unknown_connector_result.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "connector_not_found"
    assert "unknown-connector" not in str(unknown_connector_result)


@pytest.mark.asyncio
async def test_combined_desired_state_applies_every_dimension_and_repeated_upsert_is_no_op(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    desired_state = {
        "operations": [
            {"operation": "set_tool_exposure", "expected_revision": 0, "policy": {
                "mode": "direct", "groups": {"engineering": {"mode": "code_mode"}},
            }},
            activate("tool", "listItems", "disabled"),
            invocation_policy("listItems", "direct", 1),
            {"operation": "set_capability_description", "description": "Combined inventory description", "expected_revision": 1},
            {
                "operation": "update_group_permissions",
                "group_id": "engineering",
                "connector_status": "disabled",
                "capabilities": [{"capability_kind": "tool", "capability_key": "listItems", "status": "disabled"}],
            },
        ],
    }
    changed = await configuration.upsert_raw(desired_state)
    repeated_state = {
        "operations": [
            operation | {"expected_revision": operation["expected_revision"] + 1}
            if "expected_revision" in operation
            else operation
            for operation in desired_state["operations"]
        ],
    }
    unchanged = await configuration.upsert_raw(repeated_state)
    read_back = await configuration.read()

    expected = {
        "connector": _connector_state(changed)["connector"],
        "exposure": {"revision": 1, "policy": {
            "mode": "direct",
            "groups": {"engineering": {"mode": "code_mode"}},
        }},
        "capabilities": [
            {
                "capability_kind": "tool",
                "capability_key": "listItems",
                "activation_status": "disabled",
                "invocation_policy": {"mode": "direct", "revision": 2},
            }
        ],
        "capability_description": {
            "state": "overridden",
            "description": "Combined inventory description",
            "revision": 2,
        },
        "group_permissions": [
            {
                "group_id": "engineering",
                "connector_status": "disabled",
                "capabilities": [
                    {
                        "capability_kind": "tool",
                        "capability_key": "listItems",
                        "status": "disabled",
                    }
                ],
            }
        ],
    }
    assert changed.is_error is False
    assert _connector_state(changed) == expected
    assert unchanged.is_error is False
    assert _connector_state(unchanged) == expected
    assert read_back.is_error is False
    snapshot = _connector_state(read_back)
    assert snapshot["setup"]["connector"] == expected["connector"]
    assert snapshot == {**expected, **READY_TO_PUBLISH, "setup": snapshot["setup"]}


@pytest.mark.asyncio
async def test_rejected_exposure_preserves_activation_and_grants(
    create_journey: AdminConnectorConfigurationJourneyFactory, subtests: pytest.Subtests,
) -> None:
    configuration = AdminConnectorConfigurationDsl(await create_journey(administrator()))
    before = _connector_state(await configuration.read())
    for operations, code in (
        ([{"expected_revision": 0, "policy": {"mode": "deferred", "groups": {}}}], "deployment_default_required"),
        ([{"expected_revision": 1, "policy": {"mode": "direct", "groups": {}}}], "tool_exposure_revision_conflict"),
        ([{"expected_revision": 0, "policy": {"mode": "direct", "groups": {"missing": {"mode": "deferred"}}}}], "unknown_group"),
        ([{"expected_revision": 0, "policy": {"mode": "direct", "groups": {}}}] * 2, "duplicate_target"),
    ):
        with subtests.test(code=code):
            rejected = await configuration.upsert_raw({"operations": [
                activate("tool", "listItems", "disabled"),
                {"operation": "update_group_permissions", "group_id": "engineering", "connector_status": "disabled"},
                *({"operation": "set_tool_exposure", **op} for op in operations),
            ]})
            assert rejected.is_error
            assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == code
            assert _connector_state(await configuration.read()) == before


@pytest.mark.asyncio
async def test_invalid_exposure_arguments_leave_configuration_unchanged(
    create_journey: AdminConnectorConfigurationJourneyFactory, subtests: pytest.Subtests,
) -> None:
    configuration = AdminConnectorConfigurationDsl(await create_journey(administrator()))
    before = _connector_state(await configuration.read())
    for operation in (
        {"expected_revision": True, "policy": {"mode": "direct", "groups": {}}},
        {"expected_revision": -1, "policy": {"mode": "direct", "groups": {}}},
        {"expected_revision": 0, "policy": {"mode": "direct", "code_mode": True, "groups": {}}},
        {"expected_revision": 0, "policy": {"mode": "direct", "groups": {"engineering": {"mode": "invalid"}}}},
    ):
        with subtests.test(operation=operation):
            rejected = await configuration.upsert_raw({"operations": [{"operation": "set_tool_exposure", **operation}]})
            assert rejected.is_error
            assert _connector_state(await configuration.read()) == before


@pytest.mark.asyncio
async def test_combined_stale_request_rolls_back_every_configuration_dimension(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    before = await configuration.read()
    rejected = await configuration.upsert_raw(
        {
            "operations": [
                activate("tool", "listItems", "disabled"),
                invocation_policy("listItems", "direct", 0),
                {"operation": "set_capability_description", "description": "Must not persist", "expected_revision": 1},
                {
                    "operation": "update_group_permissions",
                    "group_id": "engineering",
                    "connector_status": "disabled",
                    "capabilities": [{"capability_kind": "tool", "capability_key": "listItems", "status": "disabled"}],
                },
            ],
        }
    )
    after = await configuration.read()

    assert rejected.is_error is True
    assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "revision_conflict"
    assert rejected.meta["computerlove.tech/umbod"]["guidance"]["operation_state"] == "unknown"
    assert rejected.meta["computerlove.tech/umbod"]["guidance"]["recovery"]["retry"] == "inspect_before_retry"
    instructions = rejected.meta["computerlove.tech/umbod"]["guidance"]["recovery"]["instructions"]
    assert any("admin_inspect" in instruction and READ_OPERATION in instruction for instruction in instructions)
    for instruction in instructions:
        assert instruction in rejected.content[1].text
    assert "unknown" in rejected.content[1].text
    assert "inspect_before_retry" in rejected.content[1].text
    assert _connector_state(after) == _connector_state(before)


@pytest.mark.asyncio
async def test_malformed_desired_state_is_rejected_at_mcp_tool_boundary(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(administrator())
    )
    result = await configuration.upsert_raw(
        {"operations": "this must be an array of structured declarations"}
    )
    assert result.is_error is True
    details = result.meta["computerlove.tech/umbod"]
    assert details["guidance"]["error"]["code"] == "invalid_arguments"
    assert details["guidance"]["operation_state"] == "not_started"
    assert details["guidance"]["recovery"]["retry"] == "after_correction"
    assert details["guidance"]["error"]["issues"][0]["field"] == "request.desired_state.operations"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("principal", "include_memberships"),
    [
        (non_administrator(), True),
        (principal_without_membership_claim(), False),
    ],
    ids=["non-administrator", "missing-membership-claim"],
)
async def test_unauthorized_caller_cannot_discover_administration_tools(
    create_journey: AdminConnectorConfigurationJourneyFactory,
    principal: AdministratorPrincipal,
    include_memberships: bool,
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(
            principal,
            include_memberships=include_memberships,
        )
    )
    assert ADMIN_TOOLS.isdisjoint(await configuration.available_tools())


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", [READ_TOOL, UPSERT_TOOL])
async def test_builtin_administration_success_metadata_preserves_declared_schemas(
    create_journey: AdminConnectorConfigurationJourneyFactory, tool: str,
) -> None:
    journey = await create_journey(administrator())
    async with journey.client() as client:
        before = next(item for item in await client.list_tools() if item.name == tool)
        configuration = AdminConnectorConfigurationDsl(journey)
        result = await (configuration.read() if tool == READ_TOOL else configuration.upsert_raw({"operations": []}))
        after = next(item for item in await client.list_tools() if item.name == tool)
    assert result.structured_content["result"]["operation"] == (
        READ_OPERATION if tool == READ_TOOL else UPDATE_OPERATION
    )
    metadata = result.meta["computerlove.tech/umbod"]
    assert metadata["schema_version"] == 1
    assert metadata["guidance"]["outcome"] == "success"
    assert metadata["guidance"]["operation_state"] == "completed"
    assert metadata["guidance"]["recovery"]["retry"] == "not_needed"
    assert metadata["guidance"]["error"] is None
    assert metadata["guidance"]["recovery"]["instructions"] == []
    assert metadata["guidance"]["notices"] == []
    assert metadata["guidance"]["extensions"] == {}
    assert metadata["extensions"] == {}
    assert _connector_state(result)["connector"]["connector_id"] == journey.connector.connector_id
    assert before.input_schema == after.input_schema
    assert before.output_schema == after.output_schema


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", [READ_TOOL, UPSERT_TOOL])
@pytest.mark.parametrize("connector_id,connector_kind,field", [
    ("", "native", "connector_id"),
    ("SECRET_ID", "SECRET_KIND", "connector_kind"),
])
async def test_builtin_administration_invalid_arguments_have_safe_field_diagnostics(
    create_journey: AdminConnectorConfigurationJourneyFactory, tool: str,
    connector_id: str, connector_kind: str, field: str,
) -> None:
    journey = await create_journey(administrator())
    configuration = AdminConnectorConfigurationDsl(journey, ConnectorReference(connector_kind, connector_id))
    result = await (configuration.read() if tool == READ_TOOL else configuration.upsert_raw({"operations": []}))
    metadata = result.meta["computerlove.tech/umbod"]
    assert result.is_error
    assert metadata["guidance"]["outcome"] == "failure"
    assert metadata["guidance"]["operation_state"] == "not_started"
    assert metadata["guidance"]["recovery"]["retry"] == "after_correction"
    assert metadata["guidance"]["error"]["code"] == "invalid_arguments"
    assert f"request.connector.{field}" in {issue["field"] for issue in metadata["guidance"]["error"]["issues"]}
    assert "SECRET" not in repr(result)


@pytest.mark.asyncio
async def test_disabled_feature_hides_administration_tools_from_administrator(
    create_journey: AdminConnectorConfigurationJourneyFactory,
) -> None:
    configuration = AdminConnectorConfigurationDsl(
        await create_journey(
            administrator(),
            mcp_administrator_enabled=False,
        )
    )
    assert ADMIN_TOOLS.isdisjoint(await configuration.available_tools())


@pytest.mark.asyncio
async def test_separate_hosting_removes_administrator_tools_from_public_even_for_administrator(
    create_journey: AdminConnectorConfigurationJourneyFactory,
) -> None:
    journey = await create_journey(administrator(), administrator_hosting='separate')
    configuration = AdminConnectorConfigurationDsl(journey)
    assert ADMIN_TOOLS.isdisjoint(await configuration.available_tools())
    assert (await configuration.read()).is_error
    assert (await configuration.upsert_raw({'operations': []})).is_error
