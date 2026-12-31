from pathlib import Path

import pytest
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import fastmcp_request_ctx
from mcp.shared.exceptions import MCPError

from tests.umbod.mcp.agent_session_support import AgentApplication, ExposureMode, agent_application, grant_permissions
from tests.umbod.mcp.connectors.downstream_mcp.provider_support import downstream_server
from tests.umbod.mcp.weather_support import (
    WEATHER_PROMPT, WEATHER_RESOURCE, WEATHER_TEMPLATE,
    WEATHER_TOOL, publish_weather,
)
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, ManagedCredential
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey
from umbod.mcp.connector_scope import reset_request_connector_scope, set_request_connector_scope
from umbod.mcp.auth.membership import MessageGrantReader, MessageGrants
from umbod.core.group_grants.models import AgentGrantTarget
from tests.support.connector_permissions import patch_group_permissions
from umbod.core.permissions.domain import CapabilityPermissionUpdate, ConnectorCapabilityRef, ConnectorPermissionPatch
from umbod.core.persistence import TransactionMode
from umbod.core.system_settings.target_exposure import replace_target_exposure_in_session
from umbod.core.tool_exposure import ExposureMode as Route


@pytest.mark.asyncio
async def test_downstream_reads_require_the_exact_current_kind_and_key(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct", weather=downstream_server()) as session:
        await publish_weather(session)
        await session.remove_memberships()
        async with session.mcp_client() as client:
            await session.set_direct(0, WEATHER_PROMPT)
            assert [prompt.name for prompt in await client.list_prompts()] == ["weather_weather_prompt"]
            assert await client.list_resources() == []
            assert await client.list_resource_templates() == []
            assert await client.list_tools() == []
            await client.get_prompt("weather_weather_prompt", {"city": "Oslo"})
            await session.set_direct(1, WEATHER_RESOURCE)
            assert [str(resource.uri) for resource in await client.list_resources()] == [WEATHER_RESOURCE.capability_key]
            assert await client.list_prompts() == []
            await client.read_resource(WEATHER_RESOURCE.capability_key)
            session.downstream.created.clear()
            with pytest.raises(MCPError):
                await client.get_prompt("weather_weather_prompt", {"city": "Oslo"})
            with pytest.raises(MCPError):
                await client.read_resource("data://weather/Oslo")
            with pytest.raises(ToolError):
                await client.call_tool("weather_forecast", {"city": "Oslo"})
            assert session.downstream.created == []
            await session.set_direct(2, WEATHER_TEMPLATE)
            assert [item.uri_template for item in await client.list_resource_templates()] == [WEATHER_TEMPLATE.capability_key]
            assert await client.list_resources() == []
            await client.read_resource("data://weather/Oslo")
            assert session.downstream.created == ["weather"]
            with pytest.raises(MCPError):
                await client.read_resource(WEATHER_RESOURCE.capability_key)
            assert session.downstream.created == ["weather"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "deferred", "codemode"])
async def test_downstream_tool_access_tracks_grants_across_routes(tmp_path: Path, mode: ExposureMode) -> None:
    calls: list[str] = []
    async with agent_application(tmp_path, mode, weather=downstream_server(calls)) as session:
        await publish_weather(session)
        await grant_permissions(session.database, session.group, WEATHER_TOOL)
        async with session.mcp_client() as client:
            for source in ("group", "direct"):
                if source == "direct":
                    await session.set_direct(0, WEATHER_TOOL)
                    await session.remove_memberships()
                if mode == "direct":
                    assert "weather_forecast" in {tool.name for tool in await client.list_tools()}
                    await client.call_tool("weather_forecast", {"city": source})
                else:
                    found = await client.call_tool("search_tools", {"query": "forecast"})
                    assert found.structured_content is not None
                    assert [item["tool_name"] for item in found.structured_content["matches"]] == ["weather_forecast"]
                    if mode == "deferred":
                        await client.call_tool("execute_tool", {"tool_name": "weather_forecast", "arguments": {"city": source}})
                    else:
                        await client.call_tool("execute_code", {"code": f"weather_forecast(city='{source}')"})
            assert calls == ["group", "direct"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("scope", "name"), [("", "weather_forecast"), ("weather", "forecast")])
async def test_downstream_ask_uses_original_name_and_blocks_stale_dispatch(
    tmp_path: Path, scope: str, name: str,
) -> None:
    calls: list[str] = []
    async with agent_application(tmp_path, "direct", weather=downstream_server(calls)) as session:
        await publish_weather(session)
        await grant_permissions(session.database, session.group, WEATHER_TOOL)
        await session.set_direct(0, WEATHER_PROMPT, WEATHER_RESOURCE, WEATHER_TEMPLATE)
        binding = set_request_connector_scope(scope)
        try:
            async with session.mcp_client() as client:
                visible = {tool.name for tool in await client.list_tools()}
                assert name in visible
                await session.set_ask(ConnectorInvocationPolicyKey("downstream_mcp", "weather", "forecast"))
                with pytest.raises(ToolError):
                    await client.call_tool(name, {"city": "Oslo"})
                await session.refresh_policies()
                assert {tool.name for tool in await client.list_tools()} == visible - {name}
                with pytest.raises(ToolError, match="not found or not authorized"):
                    await client.call_tool(name, {"city": "Oslo"})
                assert len(await client.list_prompts()) == 1
                assert len(await client.list_resources()) == 1
                assert len(await client.list_resource_templates()) == 1
                assert not session.downstream.created and not calls
        finally:
            reset_request_connector_scope(binding)


async def _set_weather_route(session: AgentApplication, route: Route) -> None:
    target = AgentGrantTarget(kind="agent", agent_id=session.agent_id)
    async with session.database.session(mode=TransactionMode.SERIALIZED_WRITE) as write:
        await replace_target_exposure_in_session(
            write, target, enabled=route != "direct", overrides={"connector:weather": "code_mode" if route == "direct" else route},
            registry=DEFAULT_TARGET_REGISTRY,
        )


@pytest.mark.asyncio
async def test_ask_removes_only_the_executor_without_remaining_candidates(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "deferred", weather=downstream_server()) as session:
        await publish_weather(session)
        await session.set_direct(0, WEATHER_TOOL)
        await _set_weather_route(session, "code_mode")
        async with session.mcp_client() as client:
            assert {tool.name for tool in await client.list_tools()} == {"search_tools", "execute_code", "execute_tool"}
            await session.set_ask(ConnectorInvocationPolicyKey("downstream_mcp", "weather", "forecast"))
            await session.refresh_policies()
            assert {tool.name for tool in await client.list_tools()} == {"search_tools", "execute_tool"}
            with pytest.raises(ToolError, match="not found or not authorized"):
                await client.call_tool("execute_code", {"code": "weather_forecast(city='Oslo')"})
            assert not session.downstream.created


@pytest.mark.asyncio
@pytest.mark.parametrize(("route", "next_route"), [
    ("direct", "deferred"), ("deferred", "code_mode"), ("code_mode", "direct"),
])
async def test_downstream_rechecks_route_after_capture_before_opening_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: Route, next_route: Route,
) -> None:
    changed = False

    class ReroutingReader(MessageGrantReader):
        async def read_for_credential(
            self, credential: ManagedCredential, *, connectors: bool, mixed: bool,
        ) -> MessageGrants:
            nonlocal changed
            snapshot = await super().read_for_credential(credential, connectors=connectors, mixed=mixed)
            context = fastmcp_request_ctx.get()
            if not changed and context is not None and context._srctx.method == "tools/call":
                await _set_weather_route(session, next_route)
                changed = True
            return snapshot

    monkeypatch.setattr("umbod.mcp.public_app.MessageGrantReader", ReroutingReader)
    calls: list[str] = []
    async with agent_application(tmp_path, "direct", weather=downstream_server(calls)) as session:
        await publish_weather(session)
        await session.set_direct(0, WEATHER_TOOL)
        await session.remove_memberships()
        await _set_weather_route(session, route)
        requests = {
            "direct": ("weather_forecast", {"city": "Oslo"}),
            "deferred": ("execute_tool", {"tool_name": "weather_forecast", "arguments": {"city": "Oslo"}}),
            "code_mode": ("execute_code", {"code": "weather_forecast(city='Oslo')"}),
        }
        async with session.mcp_client() as client:
            denied = await client.call_tool_mcp(*requests[route])
            assert changed
            if route == "code_mode":
                assert denied.structured_content["nested_calls"][0]["outcome"] == "failure"
            else:
                assert denied.is_error
            assert session.downstream.created == []
            assert calls == []
            await client.call_tool(*requests[next_route])
            assert calls == ["Oslo"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["sdk", "downstream"])
@pytest.mark.parametrize("change", ["direct_revoked", "inherited_regranted"])
async def test_admission_rechecks_grant_evidence_after_snapshot_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, change: str,
) -> None:
    revoked = False

    class RevokingReader(MessageGrantReader):
        async def read_for_credential(
            self, credential: ManagedCredential, *, connectors: bool, mixed: bool,
        ) -> MessageGrants:
            nonlocal revoked
            snapshot = await super().read_for_credential(credential, connectors=connectors, mixed=mixed)
            context = fastmcp_request_ctx.get()
            if not revoked and context is not None and context._srctx.method == "tools/call":
                if change == "direct_revoked":
                    await session.set_direct(1)
                else:
                    await patch_group_permissions(session.database, session.group, ConnectorPermissionPatch(
                        connectors=(), capabilities=(CapabilityPermissionUpdate(ref, "disabled"),),
                    ))
                    await grant_permissions(session.database, session.group, ref)
                revoked = True
            return snapshot

    monkeypatch.setattr("umbod.mcp.public_app.MessageGrantReader", RevokingReader)
    async with agent_application(tmp_path, "direct", weather=downstream_server()) as session:
        if provider == "downstream":
            await publish_weather(session)
            ref = WEATHER_TOOL
            name, arguments = "weather_forecast", {"city": "Oslo"}
        else:
            ref = ConnectorCapabilityRef(session.connector.identity, "tool", "read")
            name, arguments = session.connector.route("read"), {}
        await session.set_direct(0, ref)
        if change == "direct_revoked":
            await session.remove_memberships()
        else:
            await grant_permissions(session.database, session.group, ref)
        async with session.mcp_client() as client:
            assert (await client.call_tool_mcp(name, arguments)).is_error
            assert revoked
            assert session.downstream.created == []
            assert session.invocations == []
            if change == "inherited_regranted":
                assert not (await client.call_tool_mcp(name, arguments)).is_error
