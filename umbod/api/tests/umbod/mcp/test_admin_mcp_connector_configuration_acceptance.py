from tests.support.capability_operations import activate, invocation_policy
from tests.support.connector_permissions import register_group_with_grants
from tests.support.local_mcp_oauth import local_session
from umbod.config.connector_encryption import ConnectorCiphers
from umbod.logging import create_application_failure_signal
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory
import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal
from uuid import uuid4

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
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.client.client import CallToolResult
from starlette.applications import Starlette

from umbod.core.activation import ActivationStatus, CapabilityRef
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.capabilities.descriptions.overrides import ConnectorCapabilityDescriptionKey, SetCapabilityDescriptionOverride
from umbod.core.connectors.downstream_mcp.management import DownstreamConnectorCreator, DownstreamConnectorPreparation
from umbod.core.connectors.downstream_mcp.models import StaticBearerCreateConnectorDefinition
from umbod.core.connectors.downstream_mcp.stores import create_downstream_mcp_stores
from umbod.core.identity import AggregateConnectorIdentityCatalog
from umbod.core.invocation import (
    ConnectorInvocationPolicyKey,
    ConnectorInvocationPolicyUpdate,
    DatabaseConnectorInvocationPolicyStore,
)
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.config import AppConfig, McpConfig
from umbod.mcp import public_app
from umbod.mcp.logging import McpAuditRecorder
from umbod.mcp.telemetry import McpTelemetryDependencies
from tests.mcp_telemetry_fixtures import RecordingApplicationMetricsRecorder, RecordingAuditSink, RecordingMetricsServerFactory
from umbod.mcp.logging.invocation.formatting import StructuredMcpToolInvocationLogFormatter
from umbod.mcp.logging.invocation.sink import InMemoryMcpToolInvocationLogSink
from umbod.mcp.metrics import CompletedToolInvocation, InvocationOutcome, InvocationScope
from umbod.infrastructure import AppPersistenceRuntime
from umbod.mcp.context import PublicAppConfig

READ_TOOL = "admin_inspect"
UPSERT_TOOL = "admin_apply"
ADMIN_TOOLS = {"admin_discover", READ_TOOL, UPSERT_TOOL}
READ_OPERATION = "read_connector_configuration"
UPDATE_OPERATION = "update_connector_configuration"
READY_TO_PUBLISH = {"publication_state": "unpublished", "can_publish": True, "diagnostic": "ready"}


def _connector_state(result: CallToolResult) -> dict[str, Any]:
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
    sessions: AsyncExitStack
    client: Client = field(init=False)

    async def reconnect(self) -> None:
        await self.sessions.aclose()
        self.client = await self.sessions.enter_async_context(self.fresh_client())

    def transport(self) -> StreamableHttpTransport:
        asgi_transport = httpx2.ASGITransport(app=self.app)

        def create_http_client(**kwargs: Any) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(transport=asgi_transport, **kwargs)

        return StreamableHttpTransport(
            "http://localhost/mcp",
            headers={"Authorization": f"Bearer {self.token}"},
            httpx_client_factory=create_http_client,
        )

    def fresh_client(self) -> Client:
        return Client(self.transport())


@dataclass(frozen=True)
class GroupEdits:
    group_id: str
    instance_id: str
    connector_id: str

    def patch(self, **changes: object) -> dict[str, Any]:
        return {
            "operation": "patch_group_grant", "group_id": self.group_id, "instance_id": self.instance_id,
            "patch": {"operation": "patch_connectors", **changes},
        }

    def connector(self, status: str) -> dict[str, str]:
        return {"connector_id": self.connector_id, "permission_status": status}

    def tool(self, status: str, key: str = "listItems") -> dict[str, str]:
        return {**self.connector(status), "capability_kind": "tool", "capability_key": key}

    def exposure(self, revision: int, mode: str) -> dict[str, object]:
        return {"connector_id": self.connector_id, "expected_revision": revision, "mode": mode}


class AdminConnectorConfigurationDsl:
    def __init__(
        self,
        journey: AdminConnectorConfigurationJourney,
        connector: ConnectorReference | None = None,
    ) -> None:
        self._journey = journey
        self._connector = connector or journey.connector

    async def available_tools(self) -> set[str]:
        return {tool.name for tool in await self._journey.client.list_tools()}

    async def read(self) -> CallToolResult:
        return await self._journey.client.call_tool(
            READ_TOOL,
            {
                "request": {
                    "operation": READ_OPERATION,
                    "connector": asdict(self._connector),
                },
            },
            raise_on_error=False,
        )

    async def group(self, group_id: str) -> GroupEdits:
        result = await self._journey.client.call_tool(READ_TOOL, {"request": {
            "operation": "read_group_grants", "group_id": group_id,
        }})
        group = result.structured_content["result"]["result"]
        assert group["group_id"] == group_id
        return GroupEdits(group_id, group["instance_id"], self._connector.connector_id)

    async def upsert_raw(self, desired_state: object) -> CallToolResult:
        return await self._journey.client.call_tool(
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


class InventoryIds:
    def new_id(self) -> str:
        return str(uuid4())


async def create_inventory(
    config: PublicAppConfig, name: str, mode: Literal["ask", "direct"],
) -> ConnectorReference:
    database = config.persistence_runtime.database
    ciphers = ConnectorCiphers.from_settings(config.settings.connector_security)
    stores = await create_downstream_mcp_stores(
        ciphers.downstream_mcp, database,
        oauth_application_encryption_available=ciphers.oauth_application_encryption_available,
    )
    creator = DownstreamConnectorCreator(
        stores.definitions, InventoryIds(), AggregateConnectorIdentityCatalog(()),
        DownstreamConnectorPreparation(inventory_probe()), stores.unit_of_work,
    )
    definition = await creator.create(StaticBearerCreateConnectorDefinition(
        display_name=name,
        capability_description="Read inventory",
        public_path=f"/mcp/proxies/{name}",
        endpoint_url="https://inventory.example.test/mcp",
        bearer_token="acceptance-secret-token",
    ))
    connector_id = definition.connector_id
    await stores.activations.set_status(CapabilityRef(
        connector_kind="downstream_mcp", connector_id=connector_id,
        capability_kind="tool", capability_key="listItems",
    ), ActivationStatus.ENABLED)
    policies = DatabaseConnectorInvocationPolicyStore(database)
    result = await policies.compare_and_set_batch((ConnectorInvocationPolicyUpdate(
        key=ConnectorInvocationPolicyKey("downstream_mcp", connector_id, "listItems"),
        mode=mode, expected_revision=0,
    ),))
    assert isinstance(result, tuple) and len(result) == 1
    return ConnectorReference("downstream_mcp", connector_id)


async def prepare_connector(config: PublicAppConfig) -> ConnectorReference:
    await config.persistence_runtime.readiness.ensure_ready()
    database = config.persistence_runtime.database
    connector = await create_inventory(config, "inventory", "ask")
    descriptions = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    await descriptions.set(SetCapabilityDescriptionOverride(
        key=ConnectorCapabilityDescriptionKey(kind="downstream_mcp", connector_id=connector.connector_id),
        description="Custom inventory", expected_revision=0,
    ))
    await register_group_with_grants(
        database, "engineering", (connector.connector_id,),
        (ConnectorCapabilityRef(connector.connector_id, "tool", "listItems"),),
    )
    return connector


@dataclass(frozen=True)
class ConnectorIsolationArrangement:
    journey: AdminConnectorConfigurationJourney
    duplicate_capability_connector: ConnectorReference


class AdminConnectorConfigurationJourneyFactory:
    def __init__(self, stack: AsyncExitStack) -> None:
        self._stack = stack

    def prepare_settings(
        self,
        principal: AdministratorPrincipal,
        include_memberships: bool,
        mcp_administrator_enabled: bool,
    ) -> AppConfig:
        token = token_for(principal, include_memberships)
        return settings(
            token, mcp_administrator_enabled,
            simulated_admin=include_memberships and ADMINISTRATOR_GROUP in principal.memberships,
        )

    async def prepare_config(
        self, app_settings: AppConfig, *telemetry_bundles: McpTelemetryDependencies,
    ) -> PublicAppConfig:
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
        app_settings = self.prepare_settings(
            principal, include_memberships, mcp_administrator_enabled
        )
        app_settings = app_settings.model_copy(update={
            'mcp_administrator': app_settings.mcp_administrator.model_copy(update={
                'hosting': administrator_hosting,
            }),
        })
        config = await self.prepare_config(app_settings, *telemetry_bundles)
        connector = await prepare_connector(config)
        return await self.start(config, connector)

    async def isolation(self) -> ConnectorIsolationArrangement:
        app_settings = self.prepare_settings(administrator(), True, True)
        app_settings = app_settings.model_copy(update={
            'mcp_administrator': app_settings.mcp_administrator.model_copy(update={
                'hosting': 'shared',
            }),
        })
        config = await self.prepare_config(app_settings)
        connector = await prepare_connector(config)
        duplicate_connector = await create_inventory(config, "second-inventory", "direct")
        journey = await self.start(config, connector)
        return ConnectorIsolationArrangement(journey, duplicate_connector)

    async def start(
        self,
        config: PublicAppConfig,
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
        sessions = await self._stack.enter_async_context(AsyncExitStack())
        token = await local_session(app, config.settings.endpoints.mcp_base_url)
        journey = AdminConnectorConfigurationJourney(app, token, connector, sessions)
        await journey.reconnect()
        return journey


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


@pytest_asyncio.fixture
async def create_journey() -> AsyncIterator[AdminConnectorConfigurationJourneyFactory]:
    async with AsyncExitStack() as stack:
        yield AdminConnectorConfigurationJourneyFactory(stack)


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
    group = await configuration.group("engineering")
    disabled = await configuration.upsert_raw({"operations": [
        group.patch(connectors=[group.connector("disabled")], capabilities=[group.tool("disabled")]),
    ]})
    capability_granted = await configuration.upsert_raw({"operations": [
        group.patch(capabilities=[group.tool("enabled")]),
    ]})
    connector_granted = await configuration.upsert_raw({"operations": [
        group.patch(connectors=[group.connector("enabled")]),
    ]})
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
    group = await configuration.group("engineering")
    result = await configuration.upsert_raw({"operations": [
        group.patch(connectors=[group.connector("disabled")], capabilities=[group.tool("enabled", "missingTool")]),
    ]})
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
    journey = await create_journey(administrator())
    configuration = AdminConnectorConfigurationDsl(journey)
    group = await configuration.group("engineering")

    def desired_state(revision: int) -> dict[str, object]:
        return {"operations": [
            activate("tool", "listItems", "disabled"),
            invocation_policy("listItems", "direct", revision + 1),
            {"operation": "set_capability_description", "description": "Combined inventory description", "expected_revision": revision + 1},
            group.patch(
                connectors=[group.connector("disabled")], capabilities=[group.tool("disabled")],
                exposures=[group.exposure(revision, "code_mode")],
            ),
        ]}

    changed = await configuration.upsert_raw(desired_state(0))
    unchanged = await configuration.upsert_raw(desired_state(1))
    await journey.reconnect()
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
    group = await configuration.group("engineering")
    revoke = group.patch(connectors=[group.connector("disabled")])
    exposure = group.exposure(0, "deferred")
    for operations, code in (
        ([revoke, {"operation": "set_tool_exposure", "expected_revision": 0, "policy": {"mode": "deferred", "groups": {}}}], "invalid_arguments"),
        ([group.patch(connectors=[group.connector("disabled")], exposures=[group.exposure(1, "deferred")])], "tool_exposure_revision_conflict"),
        ([revoke, replace(group, group_id="missing").patch(exposures=[exposure])], "group_instance_changed"),
        ([revoke, group.patch(exposures=[exposure])], "invalid_arguments"),
        ([group.patch(exposures=[exposure, exposure])], "invalid_arguments"),
        ([group.patch(exposures=[{**exposure, "connector_id": "other"}])], "invalid_arguments"),
        ([group.patch(connectors=[{**group.connector("enabled"), "connector_id": "other"}])], "invalid_arguments"),
        ([group.patch(capabilities=[{**group.tool("enabled"), "connector_id": "other"}])], "invalid_arguments"),
        ([revoke, {"operation": "update_group_permissions", "group_id": "other", "connector_status": "enabled"}], "invalid_arguments"),
    ):
        with subtests.test(operations=operations):
            rejected = await configuration.upsert_raw({"operations": [
                activate("tool", "listItems", "disabled"), *operations,
            ]})
            assert rejected.is_error
            guidance = rejected.meta["computerlove.tech/umbod"]["guidance"]
            assert guidance["error"]["code"] == code
            if code == "group_instance_changed":
                assert guidance["operation_state"] == "not_started"
                assert guidance["recovery"]["retry"] == "after_correction"
            assert _connector_state(await configuration.read()) == before


@pytest.mark.asyncio
async def test_invalid_exposure_arguments_leave_configuration_unchanged(
    create_journey: AdminConnectorConfigurationJourneyFactory, subtests: pytest.Subtests,
) -> None:
    configuration = AdminConnectorConfigurationDsl(await create_journey(administrator()))
    before = _connector_state(await configuration.read())
    group = await configuration.group("engineering")
    for change in (
        {"expected_revision": True}, {"expected_revision": "0"}, {"expected_revision": -1},
        {"code_mode": True}, {"mode": "invalid"}, {"policy": {"mode": "direct", "groups": {}}},
    ):
        with subtests.test(change=change):
            operation = group.patch(exposures=[{**group.exposure(0, "deferred"), **change}])
            rejected = await configuration.upsert_raw({"operations": [operation]})
            assert rejected.is_error
            assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "invalid_arguments"
            assert _connector_state(await configuration.read()) == before


@pytest.mark.asyncio
async def test_combined_stale_request_rolls_back_every_configuration_dimension(
    create_journey: AdminConnectorConfigurationJourneyFactory
) -> None:
    journey = await create_journey(administrator())
    configuration = AdminConnectorConfigurationDsl(journey)
    before = await configuration.read()
    group = await configuration.group("engineering")
    rejected = await configuration.upsert_raw(
        {
            "operations": [
                activate("tool", "listItems", "disabled"),
                invocation_policy("listItems", "direct", 0),
                {"operation": "set_capability_description", "description": "Must not persist", "expected_revision": 1},
                group.patch(
                    connectors=[group.connector("disabled")], capabilities=[group.tool("disabled")],
                    exposures=[group.exposure(0, "deferred")],
                ),
            ],
        }
    )
    await journey.reconnect()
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


async def _administration_schemas(observer: Client) -> dict[str, str]:
    return {
        tool.name: json.dumps((tool.input_schema, tool.output_schema), sort_keys=True)
        for tool in await observer.list_tools()
        if tool.name in {READ_TOOL, UPSERT_TOOL} and tool.input_schema and tool.output_schema
    }


async def _read_or_empty_update(configuration: AdminConnectorConfigurationDsl, tool: str) -> CallToolResult:
    if tool == READ_TOOL:
        return await configuration.read()
    return await configuration.upsert_raw({"operations": []})


@pytest.mark.asyncio
async def test_builtin_administration_success_metadata_preserves_declared_schemas(
    create_journey: AdminConnectorConfigurationJourneyFactory, subtests: pytest.Subtests,
) -> None:
    journey = await create_journey(administrator())
    configuration = AdminConnectorConfigurationDsl(journey)
    async with journey.fresh_client() as observer:
        before = await _administration_schemas(observer)
        assert set(before) == {READ_TOOL, UPSERT_TOOL}
        for tool, operation in ((READ_TOOL, READ_OPERATION), (UPSERT_TOOL, UPDATE_OPERATION)):
            with subtests.test(tool=tool):
                result = await _read_or_empty_update(configuration, tool)
                assert result.structured_content is not None
                assert _connector_state(result)["connector"]["connector_id"] == journey.connector.connector_id
                assert result.structured_content["result"]["operation"] == operation
                assert result.meta is not None
                metadata = result.meta["computerlove.tech/umbod"]
                guidance = metadata["guidance"]
                assert metadata["schema_version"] == 1
                assert guidance["outcome"] == "success"
                assert guidance["operation_state"] == "completed"
                assert guidance["recovery"]["retry"] == "not_needed"
                assert guidance["error"] is None
                assert guidance["recovery"]["instructions"] == []
                assert guidance["notices"] == []
                assert guidance["extensions"] == {}
                assert metadata["extensions"] == {}
                assert await _administration_schemas(observer) == before


def _public_response_json(result: CallToolResult) -> str:
    return json.dumps({
        "content": [block.model_dump(mode="json", by_alias=True) for block in result.content],
        "_meta": result.meta,
        "structuredContent": result.structured_content,
    })


@pytest.mark.asyncio
async def test_builtin_administration_invalid_arguments_have_safe_field_diagnostics(
    create_journey: AdminConnectorConfigurationJourneyFactory, subtests: pytest.Subtests,
) -> None:
    journey = await create_journey(administrator())
    for connector_id, connector_kind, field_name, reason in (
        ("", "downstream_mcp", "connector_id", "invalid_length"),
        ("SECRET_ID", "SECRET_KIND", "connector_kind", "invalid_option"),
    ):
        for tool in (READ_TOOL, UPSERT_TOOL):
            with subtests.test(tool=tool, field=field_name):
                connector = ConnectorReference(connector_kind, connector_id)
                configuration = AdminConnectorConfigurationDsl(journey, connector)
                result = await _read_or_empty_update(configuration, tool)
                if "SECRET" in _public_response_json(result):
                    pytest.fail("Public response exposed sensitive connector input")
                assert result.is_error is True
                assert result.structured_content is None
                assert result.meta is not None
                guidance = result.meta["computerlove.tech/umbod"]["guidance"]
                assert guidance["outcome"] == "failure"
                assert guidance["operation_state"] == "not_started"
                assert guidance["recovery"]["retry"] == "after_correction"
                assert guidance["error"]["code"] == "invalid_arguments"
                assert (f"request.connector.{field_name}", reason) in {
                    (issue["field"], issue["reason"]) for issue in guidance["error"]["issues"]
                }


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
