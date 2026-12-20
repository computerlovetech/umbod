from collections.abc import AsyncIterator
from contextlib import contextmanager
from typing import Any, Iterator, Literal
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from fastmcp import Client, FastMCP
from fastmcp.server.auth import AccessToken
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

from messaging.models import MessagingEvent, StreamEvent
from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.messaging.stores.event_stream import (
    DatabaseEventStream,
    append_event_in_session,
)
from umbod.core.persistence import Database, DatabaseSession
from umbod.core.system_settings.provider_exposure import ExposureStore
from umbod.core.tool_exposure import ExposureDefaults
from umbod.core.activation.stores.schema import CAPABILITY_ACTIVATION_STATE_TABLE
from umbod.core.activation.stores.service import CapabilityActivationStoreService
from umbod.core.administrator import AdministratorAccess, AdministratorChanges, AdministratorDiscovery, AdministratorInspection
from umbod.core.administrator.group_grants import DatabaseAdministratorGrantReader
from umbod.core.administrator.connector_configuration import (
    AdministratorConnectorConfiguration,
    AdministratorConnectorConfigurationService,
    ConnectorReference,
)
from tests.support.administrator_configuration import InMemoryConnectorConfigurationCatalog
from umbod.core.capabilities import CapabilityIdentity
from umbod.core.capabilities.descriptions.stores.schema import (
    CAPABILITY_DESCRIPTION_OVERRIDE_TABLE,
)
from umbod.core.capabilities.descriptions.stores.service import (
    ConnectorCapabilityDescriptionOverrideStoreService,
)
from umbod.core.administrator.connector_configuration.reader import (
    CatalogAdministratorConnectorConfigurationReader,
)
from umbod.core.administrator.connector_configuration.mutation import (
    CatalogAdministratorConfigurationMutation,
)
from umbod.core.invocation import DatabaseConnectorInvocationPolicyStore
from umbod.core.permissions.stores.schema import (
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_PERMISSION_TABLE,
)
from umbod.core.permissions.stores.service import GroupPermissionStoreService
from umbod.mcp.administrator.operation_facade import AdministratorOperationFacade
from umbod.mcp.administrator.services import AdministratorServices
from umbod.mcp.administrator.operation_registration import register_administrator_operation_tools
from umbod.mcp.administrator.publication import ConnectorPublishers, PublicationOperations
from umbod.mcp.tools import McpObservedToolRegistrar
from umbod.mcp.tools.registration import McpInvocationPublisher

ConnectorKind = Literal["native", "downstream_mcp"]


def inspect_arguments(connector: dict[str, str]) -> dict[str, Any]:
    return {"request": {"operation": "read_connector_configuration", "connector": connector}}


def apply_arguments(connector: dict[str, str], desired_state: dict[str, Any]) -> dict[str, Any]:
    return {"request": {
        "operation": "update_connector_configuration", "connector": connector, "desired_state": desired_state,
    }}


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@contextmanager
def authenticated_administrator() -> Iterator[None]:
    marker = auth_context_var.set(
        AuthenticatedUser(
            AccessToken(
                token="test-admin-token",
                client_id="test-admin-client",
                scopes=[],
                claims={"groups": ["umbod-administrators"]},
            )
        )
    )
    try:
        yield
    finally:
        auth_context_var.reset(marker)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["native", "downstream_mcp"])
async def test_mcp_configuration_roundtrip_conflict_and_isolation(
    kind: ConnectorKind,
    monkeypatch: pytest.MonkeyPatch,
    database: Database,
) -> None:
    event_stream = DatabaseEventStream(database)
    connectors = tuple(
        ConnectorReference(connector_kind=kind, connector_id=identifier)
        for identifier in ("inventory", "other")
    )
    capabilities = tuple(
        CapabilityIdentity(
            connector_kind=kind,
            connector_id=connector.connector_id,
            capability_kind=capability_kind,
            capability_key=key,
        )
        for connector in connectors
        for capability_kind, key in (
            ("tool", "listItems"),
            ("prompt", "summary"),
            ("resource", "data://inventory"),
            ("resource_template", "data://inventory/{item}"),
        )
    )
    catalog = InMemoryConnectorConfigurationCatalog(connectors, capabilities)
    activations = CapabilityActivationStoreService(
        database, CAPABILITY_ACTIVATION_STATE_TABLE
    )
    policies = DatabaseConnectorInvocationPolicyStore(database)
    descriptions = ConnectorCapabilityDescriptionOverrideStoreService(
        database, CAPABILITY_DESCRIPTION_OVERRIDE_TABLE
    )
    permissions = GroupPermissionStoreService(
        database, CONNECTOR_PERMISSION_TABLE, CAPABILITY_PERMISSION_TABLE
    )
    reader = CatalogAdministratorConnectorConfigurationReader(
        catalog, activations, policies, descriptions, permissions, ExposureStore(database, ExposureDefaults())
    )
    configuration: AdministratorConnectorConfiguration = (
        AdministratorConnectorConfigurationService(
            reader,
            CatalogAdministratorConfigurationMutation(
                database, catalog, reader, descriptions, permissions, ExposureDefaults()
            ),
        )
    )
    access = AdministratorAccess("umbod-administrators")
    publisher = AsyncMock()
    publisher.assess.return_value = "ready"
    publishing = AsyncMock()
    publishing.is_published.return_value = False
    services = AdministratorServices(
        Mock(spec=AdministratorDiscovery),
        AdministratorInspection(access, configuration, DatabaseAdministratorGrantReader(database)),
        AdministratorChanges(access, configuration, Mock(), Mock()),
        Mock(),
        "groups",
        Mock(),
        Mock(),
        Mock(),
        downstream=Mock(), setup=Mock(access=Mock(has_author=Mock(return_value=False))), bindings=Mock(), deletion=Mock(), confirmation=Mock(), grants=Mock(), skill_sources=Mock(), list_github_app_connections=Mock(), namespace_deletion=Mock(),
        publication=PublicationOperations(ConnectorPublishers(publisher, publisher), publishing),
        provider_group_mappings=Mock(),
    )
    facade = AdministratorOperationFacade(services)
    server = FastMCP("configuration-test")
    register_administrator_operation_tools(
        McpObservedToolRegistrar(server, Mock(spec=McpInvocationPublisher)),
        facade, Mock(), "groups", "umbod-administrators",
    )
    target = {"connector_kind": kind, "connector_id": "inventory"}
    operations = [
        {
            "operation": "set_capability_activation",
            "capability_kind": "tool",
            "capability_key": "listItems",
            "activation_status": "disabled",
        },
        {
            "operation": "set_capability_invocation_policy",
            "capability_kind": "tool",
            "capability_key": "listItems",
            "mode": "ask",
            "expected_revision": 0,
        },
        {
            "operation": "set_capability_description",
            "description": "Inventory access",
            "expected_revision": 0,
        },
        {
            "operation": "set_capability_activation",
            "capability_kind": "prompt",
            "capability_key": "summary",
            "activation_status": "enabled",
        },
        {
            "operation": "update_group_permissions",
            "group_id": "engineering",
            "connector_status": "enabled",
            "capabilities": [
                {
                    "capability_kind": "prompt",
                    "capability_key": "summary",
                    "status": "enabled",
                }
            ],
        },
    ]
    with authenticated_administrator():
        async with Client(server) as client:
            result = await client.call_tool(
                "admin_apply",
                apply_arguments(target, {"operations": operations}),
            )
            updated = result.structured_content["result"]["result"]
            state = {**updated, "setup": "not_available", "can_publish": True, "diagnostic": "ready", "publication_state": "unpublished"}
            events = await event_stream.list_after(0, 100)
            assert [event.event.event_type for event in events] == [
                "connector.invocation_policy.changed",
                "connector.capability_activation.changed",
                "connector.capability_description_override.changed",
                "mcp.group_permission.changed",
                "mcp.group_permission.changed",
            ]
            assert events[0].event.metadata == {
                "connector_kind": kind, "connector_id": "inventory",
                "operation_name": "listItems", "mode": "ask", "revision": "1",
            }
            assert events[1].event.metadata == {
                "connector_kind": kind, "connector_id": "inventory",
                "capability_kind": "prompt", "capability_key": "summary",
            }
            assert events[2].event.metadata == {
                "connector_kind": kind, "connector_id": "inventory",
                "action": "set", "revision": "1",
            }
            assert events[3].event.metadata == {
                "group_id": "engineering", "action": "grant",
                "target_kind": "connector", "connector_id": "inventory",
            }
            assert events[4].event.metadata == {
                "group_id": "engineering", "action": "grant",
                "target_kind": "prompt", "connector_id": "inventory",
                "capability_kind": "prompt", "capability_key": "summary",
            }
            assert state["connector"] == target
            assert state["capabilities"][0]["activation_status"] == "disabled"
            assert state["capabilities"][0]["invocation_policy"] == {
                "mode": "ask",
                "revision": 1,
            }
            assert all(
                capability["invocation_policy"] is None
                for capability in state["capabilities"][1:]
            )
            assert state["group_permissions"][0]["capabilities"][1]["status"] == "enabled"
            assert (
                await client.call_tool("admin_inspect", inspect_arguments(target))
            ).structured_content["result"]["result"] == state
            other = await client.call_tool(
                "admin_inspect", inspect_arguments({**target, "connector_id": "other"})
            )
            assert other.structured_content["result"]["result"]["capability_description"] == {
                "state": "system",
                "revision": 0,
            }
            assert (
                other.structured_content["result"]["result"]["capabilities"][0]["invocation_policy"]["revision"]
                == 0
            )
            conflict_operations = [
                {
                    "operation": "set_capability_activation",
                    "capability_kind": "tool",
                    "capability_key": "listItems",
                    "activation_status": "enabled",
                },
                operations[1],
            ]
            conflict = await client.call_tool(
                "admin_apply",
                apply_arguments(target, {"operations": conflict_operations}),
                raise_on_error=False,
            )
            assert conflict.is_error
            assert await event_stream.list_after(0, 100) == events
            assert (
                await client.call_tool("admin_inspect", inspect_arguments(target))
            ).structured_content["result"]["result"] == state
            operations[1]["expected_revision"] = 1
            operations[2]["expected_revision"] = 1
            repeated = await client.call_tool(
                "admin_apply",
                apply_arguments(target, {"operations": operations}),
            )
            assert repeated.structured_content["result"]["result"] == updated
            assert await event_stream.list_after(0, 100) == events
            reverse_operations = [
                {
                    "operation": "set_capability_invocation_policy",
                    "capability_kind": "tool", "capability_key": "listItems",
                    "mode": "direct", "expected_revision": 1,
                },
                {
                    "operation": "set_capability_activation",
                    "capability_kind": "prompt", "capability_key": "summary",
                    "activation_status": "disabled",
                },
                {
                    "operation": "use_system_capability_description",
                    "expected_revision": 1,
                },
                {
                    "operation": "update_group_permissions",
                    "group_id": "engineering", "connector_status": "disabled",
                    "capabilities": [{
                        "capability_kind": "prompt", "capability_key": "summary",
                        "status": "disabled",
                    }],
                },
            ]

            async def append_then_fail(
                session: DatabaseSession, event: MessagingEvent
            ) -> StreamEvent:
                saved = await append_event_in_session(session, event)
                if event.event_type == "mcp.group_permission.changed":
                    raise RuntimeError("Event persistence failed")
                return saved

            with monkeypatch.context() as rollback_patch:
                rollback_patch.setattr(
                    "umbod.core.administrator.connector_configuration.mutation.append_event_in_session",
                    append_then_fail,
                )
                failed = await client.call_tool(
                    "admin_apply",
                    apply_arguments(target, {"operations": reverse_operations}),
                    raise_on_error=False,
                )
                assert failed.is_error
            assert await event_stream.list_after(0, 100) == events
            assert (
                await client.call_tool("admin_inspect", inspect_arguments(target))
            ).structured_content["result"]["result"] == state
            wrong_kind = await client.call_tool(
                "admin_apply",
                apply_arguments(target, {
                        "operations": [
                            {
                                "operation": "set_capability_invocation_policy",
                                "capability_kind": "prompt",
                                "capability_key": "summary",
                                "mode": "ask",
                                "expected_revision": 0,
                            }
                        ]
                    }),
                raise_on_error=False,
            )
            assert wrong_kind.is_error
            wrong_key = await client.call_tool(
                "admin_apply",
                apply_arguments(target, {
                        "operations": [
                            {
                                "operation": "set_capability_activation",
                                "capability_kind": "resource",
                                "capability_key": "summary",
                                "activation_status": "enabled",
                            }
                        ]
                    }),
                raise_on_error=False,
            )
            assert wrong_key.is_error
            assert await event_stream.list_after(0, 100) == events
            assert (
                await client.call_tool("admin_inspect", inspect_arguments(target))
            ).structured_content["result"]["result"] == state
            await client.call_tool(
                "admin_apply",
                apply_arguments(target, {"operations": reverse_operations}),
            )
            reversed_events = await event_stream.list_after(events[-1].sequence, 100)
            assert [event.event.event_type for event in reversed_events] == [
                event.event.event_type for event in events
            ]
            assert reversed_events[0].event.metadata["mode"] == "direct"
            assert reversed_events[0].event.metadata["revision"] == "2"
            assert reversed_events[2].event.metadata["action"] == "clear"
            assert reversed_events[2].event.metadata["revision"] == "2"
            assert all(
                event.event.metadata["action"] == "revoke"
                for event in reversed_events[3:]
            )
