from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from tests.mcp_fixtures import build_test_mcp
from tests.support.configuration import InMemoryConnectorCurrentConfigurationStore
from tests.support.connector_permissions import permission_grants
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.permissions.factories import create_group_permission_store
from tests.umbod.mcp.connectors.native.tools.test_connector_tool_deferred_authorization_acceptance import authenticated_groups
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.tool_exposure import Exposure, ProviderExposure
from tests.umbod.mcp.connectors.native.tools.test_connector_tool_exposure_mode_acceptance import ConnectorToolExposureMcpBuilder
from tests.umbod.mcp.connectors.native.tools.tool_support import InMemoryConnectorPublishingStore


@pytest.mark.asyncio
async def test_same_server_routes_each_caller_using_only_groups_granting_the_tool() -> None:
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",))
    for group in ("readers", "writers", "owners"):
        permissions.grant_tool(group, "slack", "list_readable_channels")
    permissions.grant_tool("unrelated", "slack", "other")
    builder = ConnectorToolExposureMcpBuilder().with_permissions(permissions)
    builder.with_exposure(ProviderExposure(mode="direct", groups={
        "writers": Exposure(mode="deferred"),
        "owners": Exposure(mode="code_mode"),
        "unrelated": Exposure(mode="direct"),
    }))
    server = await builder.build()
    for groups, expected in (
        (("writers", "unrelated"), {"search_tools", "execute_tool"}),
        (("owners",), {"search_tools", "execute_code"}),
        (("writers", "owners"), {"search_tools", "execute_tool"}),
        (("readers", "writers", "owners"), {"slack_list_readable_channels"}),
        (("readers",), {"slack_list_readable_channels"}),
    ):
        with authenticated_groups(groups):
            async with Client(server) as client:
                names = {tool.name for tool in await client.list_tools()}
                assert names == expected
                if "execute_code" not in names:
                    result = await client.call_tool("execute_code", {"code": "42"}, raise_on_error=False)
                    assert result.is_error


@pytest.mark.asyncio
async def test_overlapping_grants_allow_only_the_winning_route_for_each_tool() -> None:
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",))
    operations = ("list_channels", "list_members", "list_messages")
    builder = ConnectorToolExposureMcpBuilder().with_permissions(permissions)
    await builder.persistence.readiness.ensure_ready()
    store = await create_group_permission_store(builder.persistence.database)
    for group, grants in (("owners", operations), ("writers", operations[:2]), ("readers", operations[:1])):
        for name in grants:
            permissions.grant_tool(group, "slack", name)
        await store.update_group_permissions(permission_grants(
            group_id=group, connector_ids=("slack",),
            capabilities=tuple(ConnectorCapabilityRef("slack", "tool", name) for name in grants),
        ))
    policy = ProviderExposure(groups={
        "readers": Exposure(mode="direct"),
        "owners": Exposure(mode="code_mode"),
    })
    publications = InMemoryConnectorPublishingStore()
    await publications.publish_connector("slack")
    server = await build_test_mcp(
        builder.in_deferred_mode()._settings(),
        persistence=builder.persistence,
        provider_exposure={"connector:slack": policy},
        group_permission_runtime_state=permissions,
        connector_registrations=[builder._connector_registration()],
        connector_configuration_store=await builder._configured_connector_store(),
        connector_publishing_store=publications,
        connector_tool_mappings=[replace(builder._tool_mapping(), operation_name=name) for name in operations],
    )
    with authenticated_groups(("owners", "writers", "readers")):
        async with Client(server) as client:
            assert {tool.name for tool in await client.list_tools()} == {
                "slack_list_channels", "search_tools", "execute_tool", "execute_code",
            }
            search = await client.call_tool("search_tools", {"query": "list"})
            assert {match["tool_name"]: match["executors"] for match in search.structured_content["matches"]} == {
                "slack_list_members": ["execute_tool"],
                "slack_list_messages": ["execute_code"],
            }
            direct = await client.call_tool("slack_list_channels", {})
            deferred = await client.call_tool("execute_tool", {"tool_name": "slack_list_members", "arguments": {}})
            code = await client.call_tool("execute_code", {"code": "slack_list_messages()"})
            assert direct.structured_content == deferred.structured_content == code.structured_content["final_value"]
            with pytest.raises(ToolError, match="Unknown tool"):
                await client.call_tool("execute_tool", {"tool_name": "slack_list_channels", "arguments": {}})
            for name in ("slack_list_channels", "slack_list_members"):
                rejected = await client.call_tool("execute_code", {"code": f"{name}()"})
                assert rejected.structured_content["outcome"] == "failure"


@asynccontextmanager
async def _mixed_client(invocations: list[str]) -> AsyncIterator[Client]:
    def list_channels() -> dict[str, bool]:
        invocations.append("list_channels")
        return {"ok": True}

    builder = ConnectorToolExposureMcpBuilder().with_operation(list_channels)
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=("groups",))
    settings = builder.with_permissions(permissions)._settings()
    policies = {
        "connector:teams": ProviderExposure(groups={"engineering": Exposure(mode="deferred")}),
        "connector:discord": ProviderExposure(groups={"engineering": Exposure(mode="code_mode")}),
    }
    configuration = InMemoryConnectorCurrentConfigurationStore()
    publications = InMemoryConnectorPublishingStore()
    registrations = []
    mappings = []
    connector_ids = ("slack", "teams", "discord")
    await builder.persistence.readiness.ensure_ready()
    store = await create_group_permission_store(builder.persistence.database)
    await store.update_group_permissions(permission_grants(
        group_id="engineering", connector_ids=connector_ids,
        capabilities=tuple(ConnectorCapabilityRef(key, "tool", "list_readable_channels") for key in connector_ids),
    ))
    for connector_id in connector_ids:
        permissions.grant_tool("engineering", connector_id, "list_readable_channels")
        await configuration.save_current_configuration(connector_id, builder._configuration())
        await publications.publish_connector(connector_id)
        registrations.append({
            **builder._connector_registration(),
            "id": connector_id,
            "display_name": connector_id.title(),
        })
        mappings.append(replace(builder._tool_mapping(), connector_id=connector_id))
    server = await build_test_mcp(
        settings,
        group_permission_runtime_state=permissions,
        persistence=builder.persistence,
        provider_exposure=policies,
        connector_registrations=registrations,
        connector_configuration_store=configuration,
        connector_publishing_store=publications,
        connector_tool_mappings=mappings,
    )
    with authenticated_groups(("engineering",)):
        async with Client(server) as client:
            yield client


@pytest.mark.asyncio
async def test_mixed_providers_share_search_without_listing_indirect_tools() -> None:
    async with _mixed_client([]) as client:
        names = sorted(tool.name for tool in await client.list_tools())
        result = await client.call_tool("search_tools", {"query": "readable channels"})
    assert names == ["execute_code", "execute_tool", "search_tools", "slack_list_readable_channels"]
    assert sorted(match["tool_name"] for match in result.structured_content["matches"]) == [
        "discord_list_readable_channels",
        "teams_list_readable_channels",
    ]


@pytest.mark.asyncio
async def test_mixed_providers_can_execute_through_their_assigned_routes() -> None:
    invocations: list[str] = []
    async with _mixed_client(invocations) as client:
        direct = await client.call_tool("slack_list_readable_channels", {})
        deferred = await client.call_tool("execute_tool", {
            "tool_name": "teams_list_readable_channels", "arguments": {},
        })
        code = await client.call_tool("execute_code", {"code": "discord_list_readable_channels()"})
    assert direct.structured_content == deferred.structured_content == {"ok": True}
    assert code.structured_content["final_value"] == {"ok": True}
    assert len(invocations) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("connector_id", ["slack", "discord"])
async def test_deferred_executor_refuses_non_deferred_providers(connector_id: str) -> None:
    invocations: list[str] = []
    async with _mixed_client(invocations) as client:
        with pytest.raises(ToolError, match="Unknown tool"):
            await client.call_tool("execute_tool", {
                "tool_name": f"{connector_id}_list_readable_channels", "arguments": {},
            })
    assert invocations == []


@pytest.mark.asyncio
@pytest.mark.parametrize("connector_id", ["slack", "teams"])
async def test_code_executor_refuses_providers_without_code_mode(connector_id: str) -> None:
    invocations: list[str] = []
    async with _mixed_client(invocations) as client:
        result = await client.call_tool("execute_code", {
            "code": f"{connector_id}_list_readable_channels()",
        })
    assert result.structured_content["outcome"] == "failure"
    assert invocations == []
