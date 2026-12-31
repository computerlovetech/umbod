from asyncio import timeout

import pytest
from mcp.client.subscriptions import ToolsListChanged

from tests.support.explicit_group_grants import register_group_instance
from tests.support.mcp_http import streaming_transport
from tests.support.tool_exposure import seed_provider_exposure
from umbod.config.identity_policy import application_identities
from umbod.core.persistence import Database
from umbod.core.tool_exposure import Exposure, ProviderExposure
from umbod.hosting.servers.administrator import build_administrator_app
from umbod.infrastructure import ConfiguredPersistenceRuntimeProvider
from fastmcp import Client

from umbod.mcp.telemetry import McpTelemetryDependencies

from tests.umbod.mcp.administrator.application_support import (
    application,
    application_settings,
    telemetry as telemetry,
    transport,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["filesystem", "agent-behaviour", "sdk-authoring"])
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
        group = await client.call_tool("admin_inspect", {"request": {"operation": "read_group_grants", "group_id": "team"}})
        patch = {"operation": "set_internal_exposure", "provider_key": f"internal:{provider}", "expected_revision": 0, "mode": "code_mode"}
        update = {
            "operation": "patch_group_grant", "group_id": "team",
            "instance_id": group.structured_content["result"]["result"]["instance_id"], "patch": patch,
        }
        forbidden = await client.call_tool(
            "admin_apply", {"request": {**update, "patch": {**patch, "provider_key": "connector:unknown"}}}, raise_on_error=False,
        )
        assert forbidden.is_error
        mismatched = await client.call_tool(
            "admin_apply", {"request": {**update, "group_id": "Team"}}, raise_on_error=False,
        )
        assert mismatched.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "group_instance_changed"
        changed = await client.call_tool("admin_apply", {"request": update})
        assert changed.structured_content["result"]["result"] == {"group_id": "team", "status": "applied"}
        stale = await client.call_tool("admin_apply", {"request": update}, raise_on_error=False)
        assert stale.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "tool_exposure_revision_conflict"
        assert "read_internal_tool_exposure" in repr(stale)
        after = await client.call_tool("admin_inspect", read)
        assert after.structured_content["result"]["result"] == {"revision": 1, "policy": policy}


@pytest.mark.asyncio
async def test_dedicated_admin_uses_caller_groups_without_connector_permissions(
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
        group = await register_group_instance(persistence.database, "administrators")
        await seed_provider_exposure(persistence.database, {
            "internal:filesystem": ProviderExposure(groups={"administrators": Exposure(mode="code_mode")}),
            "connector:unrelated": ProviderExposure(groups={"administrators": Exposure(mode="deferred")}),
        })
        app = await build_administrator_app(settings, persistence, telemetry=telemetry, api_base_url="", registry=application_identities(settings).registry)
        async with (
            streaming_transport(app, settings.mcp.test_bearer_token) as http,
            Client(http) as client,
            client.listen(tools_list_changed=True) as changes,
        ):
            original = {tool.name for tool in await client.list_tools()}
            assert "admin_apply" in original and "search_tools" not in original
            operation = {"operation": "patch_group_grant", **group.model_dump()}
            patch = {"operation": "set_internal_exposure", "provider_key": "internal:administrator"}
            deferred = {"request": {**operation, "patch": {**patch, "expected_revision": 0, "mode": "deferred"}}}
            assert not (await client.call_tool("admin_apply", deferred)).is_error
            async with timeout(5):
                assert isinstance(await anext(changes), ToolsListChanged)
            assert {tool.name for tool in await client.list_tools()} == {"search_tools", "execute_tool"}
            assert (await client.call_tool("admin_apply", deferred, raise_on_error=False)).is_error
            direct = {"request": {**operation, "patch": {**patch, "expected_revision": 1, "mode": "inherit"}}}
            restored = await client.call_tool("execute_tool", {"tool_name": "admin_apply", "arguments": direct})
            assert not restored.is_error
            async with timeout(5):
                assert isinstance(await anext(changes), ToolsListChanged)
            assert {tool.name for tool in await client.list_tools()} == original
    finally:
        await persistence.shutdown()
