from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, AuthProvider
from mcp.types import CallToolResult, ElicitResult, InputRequiredResult
from pydantic import SecretStr

from tests.support.provider_group_mappings import set_mappings
from tests.umbod.mcp.agent_session_support import AGENT_GROUP, AGENT_ISSUER, managed_application, transport
from tests.umbod.mcp.connectors.downstream_mcp.provider_support import downstream_server
from tests.umbod.mcp.weather_support import WEATHER_TOOL, publish_weather
from umbod.core.callers import CallerSnapshot
from umbod.core.group_grants.models import GrantTarget
from umbod.core.group_grants.registry import configured_identities
from umbod.core.identity_directory.models import IdentityObservation
from umbod.core.identity_directory.store import DatabaseIdentityDirectory, read_observed_user
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey
from umbod.core.permissions.authority import ConnectorGrantSnapshot
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.core.persistence import Database, TransactionMode
from umbod.core.system_settings.provider_group_mappings import ProviderGroupMapping, create_provider_group_mappings_service
from umbod.core.system_settings.target_exposure import replace_target_exposure_in_session
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, create_public_managed_auth
from umbod.mcp.auth.group_scope import ALL_MCP_GROUPS, OneMcpGroup
from umbod.mcp.auth.membership import MessageGrantReader
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken


async def _observe(database: Database) -> GrantTarget:
    await DatabaseIdentityDirectory(database).observe(IdentityObservation(
        issuer=AGENT_ISSUER, subject="member", claim="groups", groups=("historical",),
        name="Member", email="", email_verification="unknown", observed_at=datetime.now(UTC),
    ))
    async with database.read_session() as session:
        user = await read_observed_user(session, AGENT_ISSUER, "member")
    assert user is not None
    return GrantTarget(kind="user", target_id=user.user_id)


def _auth(oauth: AuthProvider, database: Database) -> PublicManagedMultiAuth:
    return create_public_managed_auth(oauth, database, configured_identities(AGENT_ISSUER))


async def _verify(token: str) -> AccessToken:
    return GroupScopedAccessToken(
        token=token, client_id="client", scopes=["read"],
        group_scope=OneMcpGroup(kind="one", group_id=AGENT_GROUP) if token == "limited" else ALL_MCP_GROUPS,
        claims={"iss": AGENT_ISSUER, "sub": "member", "groups": ["mapped"]},
    )


@pytest.mark.asyncio
async def test_user_exposure_and_grants_follow_current_sources_and_token_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with managed_application(tmp_path, "direct", _auth) as host:
        monkeypatch.setattr(host.server.auth.server, "verify_token", _verify)
        registry = host.server.auth.registry
        target = await _observe(host.database)
        connector = host.connector.identity
        read = ConnectorCapabilityRef(connector, "tool", "read")
        write = ConnectorCapabilityRef(connector, "tool", "write")
        await host.set_grants(registry, target, 0, write)
        async with host.database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await replace_target_exposure_in_session(
                session, target, enabled=True, overrides={f"connector:{connector}": "deferred"}, registry=registry,
            )
        async with Client(transport(host.app, SecretStr("full"))) as client:
            tools = {tool.name for tool in await client.list_tools()}
            assert {"get_filesystem_node", "execute_tool", "search_tools"} <= tools
            assert host.connector.route("write") not in tools
            search = await client.call_tool("search_tools", {"query": "channel"})
            assert search.structured_content is not None
            assert [item["tool_name"] for item in search.structured_content["matches"]] == [host.connector.route("write")]
            capture = MessageGrantReader.read_for_caller

            async def regrant_after_capture(reader: MessageGrantReader, caller: CallerSnapshot) -> ConnectorGrantSnapshot | None:
                snapshot = await capture(reader, caller)
                await host.set_grants(registry, target, 1)
                await host.set_grants(registry, target, 2, write)
                return snapshot

            write_request = {"tool_name": host.connector.route("write"), "arguments": {}}
            with monkeypatch.context() as race:
                race.setattr(MessageGrantReader, "read_for_caller", regrant_after_capture)
                with pytest.raises(ToolError, match="SDK tool is not available"):
                    await client.call_tool("execute_tool", write_request)
                assert not host.invocations
            await client.call_tool("execute_tool", write_request)
            await set_mappings(create_provider_group_mappings_service(host.database), (
                ProviderGroupMapping(external_value="mapped", group_id=AGENT_GROUP),
            ))
            host.server.group_connector_tool_permissions.grant_tool(AGENT_GROUP, connector, "read")
            await host.set_grants(registry, target, 3, write, read)
            search = await client.call_tool("search_tools", {"query": "channel"})
            assert search.structured_content is not None
            assert sorted(item["tool_name"] for item in search.structured_content["matches"]) == sorted(
                host.connector.route(name) for name in ("write", "read")
            )
            async with Client(transport(host.app, SecretStr("limited"))) as limited:
                names = {tool.name for tool in await limited.list_tools()}
                assert host.connector.route("read") in names
                assert host.connector.route("write") not in names
                assert "execute_tool" not in names
                await limited.call_tool(host.connector.route("read"), {})
            await host.set_grants(registry, target, 4)
            with pytest.raises(ToolError, match="Unknown tool or tool not available"):
                await client.call_tool("execute_tool", write_request)
            await client.call_tool("execute_tool", {"tool_name": host.connector.route("read"), "arguments": {}})
            assert host.invocations == ["write", "read", "read"]


@pytest.mark.asyncio
async def test_shared_downstream_regrant_requires_new_human_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    async with managed_application(tmp_path, "direct", _auth, weather=downstream_server(calls)) as host:
        monkeypatch.setattr(host.server.auth.server, "verify_token", _verify)
        registry = host.server.auth.registry
        target = await _observe(host.database)
        await publish_weather(host)
        ref = WEATHER_TOOL
        await host.set_grants(registry, target, 0, ref)
        await host.set_ask(ConnectorInvocationPolicyKey("downstream_mcp", "weather", "forecast"))
        await host.refresh_policies()
        async with Client(transport(host.app, SecretStr("full"))) as client:
            name = "weather_forecast"
            assert name in {tool.name for tool in await client.list_tools()}
            args = {"city": "Oslo"}
            approval = {"connector_approval": ElicitResult(action="accept", content={"value": True})}
            old = await client.session.call_tool(name, args, allow_input_required=True)
            assert isinstance(old, InputRequiredResult)
            await host.set_grants(registry, target, 1)
            assert name not in {tool.name for tool in await client.list_tools()}
            await host.set_grants(registry, target, 2, ref)
            refused = await client.session.call_tool(name, args, request_state=old.request_state, input_responses=approval)
            assert isinstance(refused, CallToolResult) and refused.is_error
            assert not calls and not host.downstream.created
            fresh = await client.session.call_tool(name, args, allow_input_required=True)
            assert isinstance(fresh, InputRequiredResult)
            allowed = await client.session.call_tool(name, args, request_state=fresh.request_state, input_responses=approval)
            assert isinstance(allowed, CallToolResult) and not allowed.is_error
            assert calls == ["Oslo"]
