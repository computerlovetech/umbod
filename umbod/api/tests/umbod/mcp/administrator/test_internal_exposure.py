from asyncio import timeout

import pytest
from mcp.client.subscriptions import ToolsListChanged

from tests.support.explicit_group_grants import register_group_instance
from tests.support.mcp_http import streaming_transport
from tests.support.tool_exposure import seed_provider_exposure
from umbod.core.persistence import Database
from umbod.core.tool_exposure import Exposure, ProviderExposure
from umbod.hosting.servers.administrator import build_administrator_app
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from fastmcp import Client

from umbod.mcp.runtime_options import ConnectorRuntimeOptions, resolve_connector_runtime
from umbod.mcp.telemetry import McpTelemetryDependencies

from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    telemetry as telemetry,
    transport,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["filesystem", "agent-behaviour", "portable-authoring"])
async def test_admin_can_change_only_builtin_exposure(
    telemetry: McpTelemetryDependencies, provider: str,
) -> None:
    settings = application_settings()

    async def provision(database: Database) -> None:
        await register_group_instance(database, "team")

    async with application(settings, telemetry, provision=provision) as app, Client(transport(app, settings.mcp.test_bearer_token)) as client:
        read = {"request": {"operation": "read_internal_tool_exposure", "provider": provider}}
        before = await client.call_tool("admin_inspect", read)
        direct = {"mode": "direct", "groups": {}}
        assert before.structured_content["result"]["result"] == {"revision": 0, "policy": direct}
        policy = {"mode": "direct", "groups": {"team": {"mode": "code_mode"}}}
        update = {
            "operation": "update_internal_tool_exposure", "provider": provider,
            "expected_revision": 0, "policy": policy,
        }
        forbidden = await client.call_tool(
            "admin_apply", {"request": {**update, "provider": "unknown"}}, raise_on_error=False,
        )
        assert forbidden.is_error
        changed = await client.call_tool("admin_apply", {"request": update})
        assert changed.structured_content["result"]["result"] == {"revision": 1, "policy": policy}
        stale = await client.call_tool("admin_apply", {"request": update}, raise_on_error=False)
        assert stale.is_error
        assert "read_internal_tool_exposure" in repr(stale)
        after = await client.call_tool("admin_inspect", read)
        assert after.structured_content["result"]["result"] == changed.structured_content["result"]["result"]


@pytest.mark.asyncio
async def test_dedicated_admin_uses_caller_groups_without_native_connector_permissions(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()

    async def provision(database: Database) -> None:
        await seed_provider_exposure(database, {
            "internal:administrator": ProviderExposure(mode="deferred", groups={"administrators": Exposure(mode="code_mode")}),
        })

    async with (
        application(settings, telemetry, provision=provision) as app,
        Client(transport(app, settings.mcp.test_bearer_token)) as client,
    ):
        assert {tool.name for tool in await client.list_tools()} == {"search_tools", "execute_code"}
        result = await client.call_tool("execute_code", {"code": "admin_discover(request={'operation': 'list_groups'})"})
        assert result.structured_content["outcome"] == "success"
        assert result.structured_content["nested_calls"][0]["tool_name"] == "admin_discover"


@pytest.mark.asyncio
async def test_dedicated_admin_reloads_its_own_policy_and_notifies_connected_clients(
    telemetry: McpTelemetryDependencies,
) -> None:
    settings = application_settings()
    persistence = ConfiguredPersistenceRuntimeProvider(settings.connector_store).create()
    try:
        await persistence.readiness.ensure_ready()
        await register_group_instance(persistence.database, "administrators")
        await seed_provider_exposure(persistence.database, {
            "internal:filesystem": ProviderExposure(groups={"administrators": Exposure(mode="code_mode")}),
            "connector:unrelated": ProviderExposure(groups={"administrators": Exposure(mode="deferred")}),
        })
        runtime = await resolve_connector_runtime(settings, ConnectorRuntimeOptions(connector_registrations=[]), persistence)
        app = await build_administrator_app(settings, runtime, persistence, telemetry=telemetry, api_base_url="")
        async with (
            streaming_transport(app, settings.mcp.test_bearer_token) as http,
            Client(http) as client,
            client.listen(tools_list_changed=True) as changes,
        ):
            original = {tool.name for tool in await client.list_tools()}
            assert "admin_apply" in original and "search_tools" not in original
            operation = {"operation": "update_internal_tool_exposure", "provider": "administrator"}
            policy = {"mode": "direct", "groups": {"administrators": {"mode": "deferred"}}}
            deferred = {"request": {**operation, "expected_revision": 0, "policy": policy}}
            assert not (await client.call_tool("admin_apply", deferred)).is_error
            async with timeout(5):
                assert isinstance(await anext(changes), ToolsListChanged)
            assert {tool.name for tool in await client.list_tools()} == {"search_tools", "execute_tool"}
            assert (await client.call_tool("admin_apply", deferred, raise_on_error=False)).is_error
            direct = {"request": {**operation, "expected_revision": 1, "policy": {"mode": "direct", "groups": {}}}}
            restored = await client.call_tool("execute_tool", {"tool_name": "admin_apply", "arguments": direct})
            assert not restored.is_error
            async with timeout(5):
                assert isinstance(await anext(changes), ToolsListChanged)
            assert {tool.name for tool in await client.list_tools()} == original
    finally:
        await persistence.shutdown()
