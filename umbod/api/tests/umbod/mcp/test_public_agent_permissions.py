from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from umbod.core.groups import GroupInstance
from umbod.core.administrator.action_reviews import GroupReview, ReviewActor, ReviewDecision, create_action_reviews
from umbod.core.invocation import DatabaseConnectorInvocationPolicyStore
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyUpdate
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorPermissionUpdate,
    GroupPermissionSet,
    UpdateGroupPermissionsRequest,
)
from umbod.core.permissions.factories import create_group_instance_permission_reader, create_group_permission_store
from umbod.core.permissions.ports import GroupInstancePermissionReader
from umbod.core.persistence import Database
from umbod.core.system_settings import UpdatePortableConnectorSettings, create_system_settings_service
from tests.umbod.mcp.agent_session_support import (
    AGENT_GROUP,
    ALLOWED_TOOL,
    DENIED_TOOL,
    AGENT_ADMIN,
    ExposureMode,
    grant_permissions,
    agent_session,
)

async def _discover(client: Client, mode: ExposureMode) -> set[str]:
    if mode == "direct":
        return {tool.name for tool in await client.list_tools()}
    result = await client.call_tool("search_tools", {"query": "channel"})
    assert result.structured_content is not None
    return {match["tool_name"] for match in result.structured_content["matches"]}


async def _invoke(client: Client, mode: ExposureMode, name: str) -> bool:
    if mode == "direct":
        result = await client.call_tool(name, {})
    elif mode == "deferred":
        result = await client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})
    else:
        result = await client.call_tool("execute_code", {"code": f"{name}()"}, raise_on_error=False)
        return not result.is_error and (result.structured_content or {}).get("outcome") == "success"
    return not result.is_error


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "deferred", "codemode"])
async def test_agent_http_discovers_and_invokes_only_current_exact_native_grants(tmp_path: Path, mode: ExposureMode) -> None:
    async with agent_session(tmp_path, mode) as session:
        assert await _discover(session.client, mode) == {"slack_read"}
        assert await _invoke(session.client, mode, "slack_read")
        if mode == "codemode":
            assert not await _invoke(session.client, mode, "slack_write")
        else:
            with pytest.raises(ToolError):
                await _invoke(session.client, mode, "slack_write")
        with pytest.raises(ToolError):
            await session.client.call_tool("unrelated_extension", {})
        await session.permissions.update_group_permissions(UpdateGroupPermissionsRequest(
            group_id=AGENT_GROUP, connectors=(), capabilities=(CapabilityPermissionUpdate(ALLOWED_TOOL, "disabled"),),
        ))
        assert await _discover(session.client, mode) == set()
        if mode == "codemode":
            assert not await _invoke(session.client, mode, "slack_read")
        else:
            with pytest.raises(ToolError):
                await _invoke(session.client, mode, "slack_read")
        assert session.invocations == ["read"]


@pytest.mark.asyncio
async def test_agent_cannot_run_an_ask_tool_without_human_approval(tmp_path: Path) -> None:
    async with agent_session(tmp_path, "direct") as session:
        policy = DatabaseConnectorInvocationPolicyStore(session.database)
        await policy.compare_and_set_batch((ConnectorInvocationPolicyUpdate(
            key=ConnectorInvocationPolicyKey("native", "slack", "read"), mode="ask", expected_revision=0,
        ),))
        with pytest.raises(ToolError):
            await session.client.call_tool("slack_read", {})
        assert session.invocations == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["discovery", "invocation"])
async def test_replaced_group_after_bearer_verification_cannot_authorize_stale_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: Literal["discovery", "invocation"],
) -> None:
    replaced = False

    def replace_group_on_permission_read(database: Database) -> GroupInstancePermissionReader:
        reader = create_group_instance_permission_reader(database)

        class ReplacingGroupReader:
            async def read_for_group_instance(self, group: GroupInstance) -> GroupPermissionSet:
                nonlocal replaced
                permissions = await create_group_permission_store(database)
                await permissions.update_group_permissions(UpdateGroupPermissionsRequest(
                    group_id=group.group_id,
                    connectors=(ConnectorPermissionUpdate("slack", "disabled"),),
                    capabilities=(CapabilityPermissionUpdate(ALLOWED_TOOL, "disabled"),),
                ))
                reviews = create_action_reviews(database)
                actor = ReviewActor(subject="administrator", issuer="example")
                prepared = await reviews.prepare_workspace_group(group.group_id, 1, actor)
                assert isinstance(prepared, GroupReview)
                removed = await reviews.decide_gui(prepared.interaction_id, actor, ReviewDecision.APPROVE, operation="delete_group")
                assert isinstance(removed, GroupReview) and removed.status == "completed"
                await grant_permissions(permissions, DENIED_TOOL)
                replaced = True
                return await reader.read_for_group_instance(group)

        return ReplacingGroupReader()

    monkeypatch.setattr("umbod.mcp.public_app.create_group_instance_permission_reader", replace_group_on_permission_read)
    async with agent_session(tmp_path, "deferred") as session:
        if operation == "discovery":
            assert await session.client.list_tools() == []
        else:
            with pytest.raises(ToolError):
                await _invoke(session.client, "deferred", "slack_write")
        assert replaced
        assert session.invocations == []


@pytest.mark.asyncio
async def test_revoked_agent_is_rejected_on_the_next_http_request_with_same_session(tmp_path: Path) -> None:
    async with agent_session(tmp_path, "direct") as session:
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
        authorized = {"Authorization": f"Bearer {session.token.get_secret_value()}"}
        initialized = await session.http.post("/mcp", headers={**headers, **authorized}, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "agent", "version": "1.0"}},
        })
        assert initialized.status_code == 200
        headers["Mcp-Session-Id"] = initialized.headers["Mcp-Session-Id"]
        authenticated_headers = {**headers, **authorized}
        notification = await session.http.post("/mcp", headers=authenticated_headers, json={
            "jsonrpc": "2.0", "method": "notifications/initialized",
        })
        assert notification.status_code == 202
        payload = {"jsonrpc": "2.0", "method": "tools/list", "id": 2}
        accepted = await session.http.post("/mcp", headers=authenticated_headers, json=payload)
        assert accepted.status_code == 200 and "slack_read" in accepted.text
        assert await session.credentials.revoke(AGENT_ADMIN, session.agent_id)
        for next_headers in (authenticated_headers, headers):
            response = await session.http.post("/mcp", headers=next_headers, json=payload)
            assert response.status_code == 401


@pytest.mark.asyncio
async def test_enabled_portable_submission_never_accepts_agent_credentials(tmp_path: Path) -> None:
    async with agent_session(tmp_path, "direct") as session:
        await create_system_settings_service(session.database).set_portable_connectors_enabled(
            "administrator", UpdatePortableConnectorSettings(portable_connectors_enabled=True),
        )
        name = "portable_connector_submit_revision"
        assert name not in {tool.name for tool in await session.client.list_tools()}
        result = await session.client.call_tool(
            name, {"draft_id": str(uuid4()), "revision_id": str(uuid4())}, raise_on_error=False,
        )
        assert result.is_error
        assert result.structured_content is None
