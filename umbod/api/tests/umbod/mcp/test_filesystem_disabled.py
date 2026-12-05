import asyncio
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from fastmcp import Client, FastMCP
from pydantic import SecretStr

from messaging.models import MessagingEvent
from tests.mcp_fixtures import build_test_mcp
from tests.persistence_runtime import create_inmemory_runtime
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from tests.support.connector_plugins import SlackAdminConfiguration
from tests.umbod.mcp.connectors.native.tools.test_published_connectors_mcp_tools_acceptance import (
    ConnectorToolMapping,
    InMemoryConnectorPublishingStore,
)
from tests.umbod.mcp.filesystem.conftest import caller_snapshot
from umbod.config import AppConfig, McpConfig
from umbod.config.identity_policy import filesystem_managed_issuer
from umbod.core.callers import AuthenticationProvenance
from umbod.core.connectors.native.runtime import ConnectorRuntime
from umbod.core.filesystem.authorization.discovery import FilesystemOperation
from umbod.core.messaging import DatabaseEventStream
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.mcp import public_app
from umbod.mcp.context import PublicAppConfig
from umbod.mcp.filesystem import CurrentFilesystemCallerCapture, FilesystemVisibilityMiddleware
from umbod.mcp.filesystem.discovery import FilesystemToolVisibility
from umbod.mcp.public_app import build_starlette_app, create_runtime_context
from umbod.mcp.runtime_adapters import create_configured_downstream_client_factory, create_configured_openapi_runtime_adapters
from umbod.mcp.runtime_options import ConnectorRuntimeSourceStores, StoreBackedConnectorRuntimeStateSourceStrategy
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry

FILESYSTEM_TOOLS = {
    "filesystem_browse",
    "filesystem_upload",
    "filesystem_begin_upload",
    "filesystem_complete_upload",
    "filesystem_replace_content",
    "filesystem_delete_file",
    "filesystem_share",
    "filesystem_search_sharing_recipients",
    "create_filesystem_file",
    "create_filesystem_directory",
    "get_filesystem_node",
    "list_filesystem_children",
    "update_filesystem_node",
}
FILESYSTEM_RESOURCE_TEMPLATE = "umbod://filesystem/files/{node_id}"
CONNECTOR_TOOL = "slack_read_messages"


def _read_messages(channel_id: str) -> dict[str, Any]:
    return {"channel_id": channel_id, "messages": [{"text": "Launch update is ready"}]}


def _settings(enabled: bool) -> AppConfig:
    return AppConfig(filesystem={"enabled": enabled})


@pytest.fixture
def every_filesystem_operation_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    caller = caller_snapshot(
        "alice", filesystem_managed_issuer(AppConfig()), (), AuthenticationProvenance.UPSTREAM_VERIFIED,
    )
    monkeypatch.setattr(CurrentFilesystemCallerCapture, "capture", Mock(return_value=caller))
    monkeypatch.setattr(FilesystemToolVisibility, "capture", AsyncMock(return_value=frozenset(FilesystemOperation)))


@pytest.fixture
def content_storage(monkeypatch: pytest.MonkeyPatch) -> Mock:
    driver = Mock(side_effect=public_app.create_content_driver)
    monkeypatch.setattr(public_app, "create_content_driver", driver)
    return driver


async def _server_with_connector(enabled: bool) -> FastMCP:
    configuration_store = InMemoryConnectorCurrentConfigurationStore()
    publishing_store = InMemoryConnectorPublishingStore()
    await configuration_store.save_current_configuration("slack", SlackAdminConfiguration(
        workspace_name="Computerlove", bot_token=SecretStr("xoxb-valid"), default_channel_id="C-PROJECT-ALPHA",
    ))
    await publishing_store.publish_connector("slack")
    return await build_test_mcp(
        _settings(enabled), None,
        connector_registrations=[{
            "id": "slack", "display_name": "Slack", "capability_description": "Access connector capabilities.",
            "description": "Connects to Slack workspaces and channels", "configuration_schema": SlackAdminConfiguration,
        }],
        connector_configuration_store=configuration_store, connector_publishing_store=publishing_store,
        connector_tool_mappings=[ConnectorToolMapping(
            connector_id="slack", operation_name="read_messages",
            description="Read Slack channel messages.", operation=_read_messages,
        )],
    )


async def _registered_tools(server: FastMCP) -> set[str]:
    return {tool.name for provider in server.providers for tool in await provider.list_tools()}


async def _registered_resources(server: FastMCP) -> set[str]:
    return {
        *[str(resource.uri) for provider in server.providers for resource in await provider.list_resources()],
        *[str(template.uri_template) for provider in server.providers for template in await provider.list_resource_templates()],
    }


@pytest_asyncio.fixture
async def enabled_server(every_filesystem_operation_visible: None, content_storage: Mock) -> AsyncIterator[FastMCP]:
    server = await _server_with_connector(True)
    yield server
    await server.persistence_runtime.shutdown()


@pytest_asyncio.fixture
async def disabled_server(every_filesystem_operation_visible: None, content_storage: Mock) -> AsyncIterator[FastMCP]:
    server = await _server_with_connector(False)
    yield server
    await server.persistence_runtime.shutdown()


@pytest.mark.asyncio
async def test_enabled_filesystem_registers_its_tools_and_resources(
    enabled_server: FastMCP, content_storage: Mock,
) -> None:
    async with Client(enabled_server) as client:
        tools = {tool.name for tool in await client.list_tools()}
        templates = {str(template.uri_template) for template in await client.list_resource_templates()}

    assert tools == FILESYSTEM_TOOLS | {CONNECTOR_TOOL}
    assert templates == {FILESYSTEM_RESOURCE_TEMPLATE}
    assert FILESYSTEM_TOOLS <= await _registered_tools(enabled_server)
    assert FILESYSTEM_RESOURCE_TEMPLATE in await _registered_resources(enabled_server)
    assert any(isinstance(middleware, FilesystemVisibilityMiddleware) for middleware in enabled_server.middleware)
    content_storage.assert_called_once()


@pytest.mark.asyncio
async def test_disabled_filesystem_registers_no_tool(disabled_server: FastMCP) -> None:
    async with Client(disabled_server) as client:
        listed = {tool.name for tool in await client.list_tools()}
    registered = await _registered_tools(disabled_server)

    assert listed == {CONNECTOR_TOOL}
    assert registered.isdisjoint(FILESYSTEM_TOOLS)
    assert not any("filesystem" in name for name in registered)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", sorted(FILESYSTEM_TOOLS))
async def test_disabled_filesystem_tool_is_unknown_rather_than_forbidden(disabled_server: FastMCP, tool: str) -> None:
    async with Client(disabled_server) as client:
        result = await client.call_tool(tool, {}, raise_on_error=False)

    assert result.is_error
    assert "Unknown tool" in result.content[0].text
    assert "permission" not in result.content[0].text.lower()


@pytest.mark.asyncio
async def test_disabled_filesystem_registers_no_resource_or_template(disabled_server: FastMCP) -> None:
    async with Client(disabled_server) as client:
        listed_templates = await client.list_resource_templates()
        listed_resources = {str(resource.uri) for resource in await client.list_resources()}
    registered = await _registered_resources(disabled_server)

    assert listed_templates == []
    assert not any("filesystem" in uri for uri in listed_resources | registered)


@pytest.mark.asyncio
async def test_disabled_filesystem_installs_no_visibility_middleware_discovery_runtime_or_content_storage(
    disabled_server: FastMCP, content_storage: Mock,
) -> None:
    assert not any(isinstance(middleware, FilesystemVisibilityMiddleware) for middleware in disabled_server.middleware)
    assert not hasattr(disabled_server, "filesystem_discovery_runtime")
    content_storage.assert_not_called()


@pytest.mark.asyncio
async def test_connector_tools_work_without_the_filesystem(disabled_server: FastMCP) -> None:
    async with Client(disabled_server) as client:
        result = await client.call_tool(CONNECTOR_TOOL, {"channel_id": "C-PROJECT-ALPHA"})

    assert result.is_error is False
    assert result.structured_content == _read_messages("C-PROJECT-ALPHA")


@pytest.mark.asyncio
async def test_public_server_starts_and_reconciles_projection_events_without_the_filesystem(
    content_storage: Mock,
) -> None:
    persistence = create_inmemory_runtime()
    await persistence.readiness.ensure_ready()
    settings = AppConfig(
        mcp=McpConfig(auth_mode="none", messaging_transport="http", metrics_enabled=False, downstream_discovery_enabled=False),
        connector_security={"configuration_secret": "test-secret"},
        filesystem={"enabled": False},
    )
    config = PublicAppConfig(
        settings=settings, telemetry=create_configured_mcp_telemetry(settings),
        connector_runtime=ConnectorRuntime(
            connector_registrations=[], connector_configuration_store=None,
            connector_publishing_store=None, connector_tool_mappings=[],
        ),
        source_stores=ConnectorRuntimeSourceStores(),
        configured_source_strategy=StoreBackedConnectorRuntimeStateSourceStrategy(),
        stateless_http=True, api_base_url=None, persistence_runtime=persistence,
        group_permission_runtime_state=InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",)),
    )
    context = await create_runtime_context(
        config,
        downstream_client_factory=await create_configured_downstream_client_factory(settings, persistence.database),
        openapi_adapters=create_configured_openapi_runtime_adapters(settings),
    )
    app = await build_starlette_app(context)
    health = context.mcp.runtime_projection_health

    async with app.router.lifespan_context(app):
        assert health.ready
        stream = DatabaseEventStream(persistence.database)
        await stream.append(MessagingEvent(event_type="filesystem.discovery_changed", subject="dormant"))
        final_event = await stream.append(MessagingEvent(event_type="mcp.group_permission.changed", subject="readers"))
        async with asyncio.timeout(5):
            while health.last_applied_sequence < final_event.sequence:
                await asyncio.sleep(0.01)
        assert health.ready

    assert not hasattr(context.mcp, "filesystem_discovery_runtime")
    content_storage.assert_not_called()
