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
    ConnectorCapabilityRef,
    GroupPermissionSet,
    UpdateGroupPermissionsRequest,
)
from umbod.core.permissions.factories import create_group_instance_permission_reader, create_group_permission_store
from umbod.core.permissions.ports import GroupInstancePermissionReader
from umbod.core.persistence import Database
from umbod.core.system_settings import UpdateSdkConnectorSettings, create_system_settings_service
from tests.umbod.mcp.agent_session_support import (
    AGENT_GROUP,
    AgentApplication,
    AGENT_ADMIN,
    ExposureMode,
    grant_permissions,
    agent_application,
)

async def _discover(client: Client, mode: ExposureMode) -> set[str]:
    if mode == "direct":
        return {tool.name for tool in await client.list_tools()}
    result = await client.call_tool("search_tools", {"query": "channel"})
    assert result.structured_content is not None
    return {match["tool_name"] for match in result.structured_content["matches"]}


async def _invoke(client: Client, session: AgentApplication, mode: ExposureMode, operation: str) -> bool:
    name = session.connector.route(operation)
    if mode == "direct":
        result = await client.call_tool(name, {})
    elif mode == "deferred":
        result = await client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})
    else:
        result = await client.call_tool("execute_code", {"code": f"{session.connector.code(operation)}()"}, raise_on_error=False)
        return not result.is_error and (result.structured_content or {}).get("outcome") == "success"
    return not result.is_error


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "deferred", "codemode"])
async def test_agent_http_discovers_and_invokes_only_current_exact_managed_grants(tmp_path: Path, mode: ExposureMode) -> None:
    async with agent_application(tmp_path, mode) as session, session.mcp_client() as client:
        assert await _discover(client, mode) == {session.connector.route("read")}
        assert await _invoke(client, session, mode, "read")
        if mode == "codemode":
            assert not await _invoke(client, session, mode, "write")
        else:
            with pytest.raises(ToolError):
                await _invoke(client, session, mode, "write")
        with pytest.raises(ToolError):
            await client.call_tool("unrelated_extension", {})
        await session.permissions.update_group_permissions(UpdateGroupPermissionsRequest(
            group_id=AGENT_GROUP, connectors=(), capabilities=(CapabilityPermissionUpdate(ConnectorCapabilityRef(session.connector.identity, "tool", "read"), "disabled"),),
        ))
        assert await _discover(client, mode) == set()
        if mode == "codemode":
            assert not await _invoke(client, session, mode, "read")
        else:
            with pytest.raises(ToolError):
                await _invoke(client, session, mode, "read")
        assert session.invocations == ["read"]


@pytest.mark.asyncio
async def test_agent_cannot_run_an_ask_tool_without_human_approval(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as session, session.mcp_client() as client:
        policy = DatabaseConnectorInvocationPolicyStore(session.database)
        await policy.compare_and_set_batch((ConnectorInvocationPolicyUpdate(
            key=ConnectorInvocationPolicyKey("sdk", session.connector.identity, "read"), mode="ask", expected_revision=0,
        ),))
        with pytest.raises(ToolError):
            await client.call_tool(session.connector.route("read"), {})
        assert session.authorization_denials == ["read"]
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
                    connectors=(),
                    capabilities=(CapabilityPermissionUpdate(ConnectorCapabilityRef(session.connector.identity, "tool", "read"), "disabled"),),
                ))
                reviews = create_action_reviews(database)
                actor = ReviewActor(subject="administrator", issuer="example")
                prepared = await reviews.prepare_workspace_group(group.group_id, 1, actor)
                assert isinstance(prepared, GroupReview)
                removed = await reviews.decide_gui(prepared.interaction_id, actor, ReviewDecision.APPROVE, operation="delete_group")
                assert isinstance(removed, GroupReview) and removed.status == "completed"
                await grant_permissions(permissions, ConnectorCapabilityRef(session.connector.identity, "tool", "write"))
                replaced = True
                return await reader.read_for_group_instance(group)

        return ReplacingGroupReader()

    monkeypatch.setattr("umbod.mcp.public_app.create_group_instance_permission_reader", replace_group_on_permission_read)
    async with agent_application(tmp_path, "deferred") as session, session.mcp_client() as client:
        if operation == "discovery":
            assert await client.list_tools() == []
        else:
            with pytest.raises(ToolError):
                await _invoke(client, session, "deferred", "write")
        assert replaced
        assert session.invocations == []


@pytest.mark.asyncio
async def test_revoked_agent_is_rejected_on_the_next_http_request_with_same_session(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as session, session.http_client() as http:
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
        authorized = {"Authorization": f"Bearer {session.token.get_secret_value()}"}
        initialized = await http.post("/mcp", headers={**headers, **authorized}, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "agent", "version": "1.0"}},
        })
        assert initialized.status_code == 200
        headers["Mcp-Session-Id"] = initialized.headers["Mcp-Session-Id"]
        authenticated_headers = {**headers, **authorized}
        notification = await http.post("/mcp", headers=authenticated_headers, json={
            "jsonrpc": "2.0", "method": "notifications/initialized",
        })
        assert notification.status_code == 202
        payload = {"jsonrpc": "2.0", "method": "tools/list", "id": 2}
        accepted = await http.post("/mcp", headers=authenticated_headers, json=payload)
        assert accepted.status_code == 200 and session.connector.route("read") in accepted.text
        assert await session.credentials.revoke(AGENT_ADMIN, session.agent_id)
        for next_headers in (authenticated_headers, headers):
            response = await http.post("/mcp", headers=next_headers, json=payload)
            assert response.status_code == 401


@pytest.mark.asyncio
async def test_enabled_sdk_submission_never_accepts_agent_credentials(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as session, session.mcp_client() as client:
        await create_system_settings_service(session.database).set_sdk_connectors_enabled(
            "administrator", UpdateSdkConnectorSettings(sdk_connectors_enabled=True),
        )
        name = "sdk_connector_submit_revision"
        assert name not in {tool.name for tool in await client.list_tools()}
        result = await client.call_tool(
            name, {"draft_id": str(uuid4()), "revision_id": str(uuid4())}, raise_on_error=False,
        )
        assert result.is_error
        assert result.structured_content is None
