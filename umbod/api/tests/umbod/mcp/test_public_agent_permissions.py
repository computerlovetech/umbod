from asyncio import gather
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, StaticTokenVerifier
from pydantic import SecretStr

from mcp.shared.exceptions import MCPError
from umbod.core.group_grants.authorization import InvalidManagedCredential
from umbod.core.group_grants.registry import DEFAULT_IDENTITIES, DEFAULT_TARGET_REGISTRY, ManagedCredential
from umbod.core.permissions.authority import ConnectorGrantSnapshot, ConnectorProjectionUnavailable
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, create_public_managed_auth, verified_managed_credential
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.agent_tokens import (
    AgentCredentialService, CreateAgent, RotateAgentCredential, UpdateAgent, create_agent_credential_service,
)
from umbod.core.credential_expiry import SystemCredentialClock
from umbod.core.group_grants.models import AgentGrantTarget
from umbod.mcp.auth.capability_permissions import CapabilityMembershipRules, ExactCapabilityGrants, PersistedCapabilityAuthority
from umbod.mcp.auth.membership import (
    DeniedManagedGrants, McpCallerSnapshotMiddleware, MessageGrantReader, MessageGrants,
)
from umbod.mcp.connector_scope import reset_request_connector_scope, set_request_connector_scope
from umbod.core.administrator.action_reviews import GroupReview, ReviewActor, ReviewDecision, create_action_reviews
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionPatch,
)
from tests.support.connector_permissions import patch_group_permissions, register_group_with_grants
from umbod.core.groups import GroupInstance
from umbod.core.permissions.management import ConnectorGrantManagementService
from umbod.core.persistence import Database, TransactionMode
from umbod.core.system_settings.target_exposure import read_target_exposure, replace_target_exposure_in_session
from umbod.core.tool_exposure import ExposureMode as ProviderMode
from umbod.core.tool_exposure import Exposure, ProviderExposure
from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.explicit_group_grants import register_group_instance
from tests.umbod.core.permissions.connector_grants.targets import TOOL, shared_catalog
from tests.umbod.mcp.sdk_draft_support import assert_submission_hidden, draft_harness
from tests.umbod.mcp.agent_session_support import (
    AGENT_GROUP,
    AgentApplication,
    managed_application,
    AGENT_ADMIN,
    ExposureMode,
    grant_permissions,
    agent_application,
    transport,
)


async def _set_target_exposure(session: AgentApplication, *, enabled: bool, mode: ProviderMode) -> None:
    target = AgentGrantTarget(kind="agent", agent_id=session.agent_id)
    async with session.database.session(mode=TransactionMode.SERIALIZED_WRITE) as write:
        await replace_target_exposure_in_session(
            write, target, enabled=enabled, overrides={f"connector:{session.connector.identity}": mode},
            registry=DEFAULT_TARGET_REGISTRY,
        )


async def _discover(client: Client, mode: ExposureMode) -> set[str]:
    if mode == "direct":
        return {tool.name for tool in await client.list_tools()}
    result = await client.call_tool("search_tools", {"query": "channel"})
    assert result.structured_content is not None
    return {match["tool_name"] for match in result.structured_content["matches"]}


async def _assert_search_hidden(client: Client) -> None:
    with pytest.raises(ToolError):
        await client.call_tool("search_tools", {"query": "channel"})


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
@pytest.mark.parametrize("direct_only", [True, False])
async def test_agent_http_discovers_and_invokes_only_current_exact_managed_grants(
    tmp_path: Path, mode: ExposureMode, direct_only: bool,
) -> None:
    async with agent_application(tmp_path, mode) as session, session.mcp_client() as client:
        read = ConnectorCapabilityRef(session.connector.identity, "tool", "read")
        if direct_only:
            await session.set_direct(0, read)
            await session.remove_memberships()
        assert await _discover(client, mode) == {session.connector.route("read")}
        assert await _invoke(client, session, mode, "read")
        if mode == "codemode":
            assert not await _invoke(client, session, mode, "write")
        else:
            with pytest.raises(ToolError):
                await _invoke(client, session, mode, "write")
        with pytest.raises(ToolError):
            await client.call_tool("unrelated_extension", {})
        if direct_only:
            await session.set_direct(1)
        else:
            await patch_group_permissions(session.database, session.group, ConnectorPermissionPatch(
                connectors=(), capabilities=(CapabilityPermissionUpdate(read, "disabled"),),
            ))
        assert await client.list_tools() == []
        await _assert_search_hidden(client)
        if mode == "codemode":
            assert not await _invoke(client, session, mode, "read")
        else:
            with pytest.raises(ToolError):
                await _invoke(client, session, mode, "read")
        assert session.invocations == ["read"]


@pytest.mark.asyncio
async def test_direct_deployment_uses_current_target_gate_without_groups_or_catalog_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with agent_application(tmp_path, "direct") as session, session.mcp_client() as client:
        await session.set_direct(
            0, ConnectorCapabilityRef(session.connector.identity, "tool", "read"),
            ConnectorCapabilityRef(session.connector.identity, "tool", "write"),
        )
        await session.remove_memberships()
        direct = {session.connector.route("read"), session.connector.route("write")}
        await _set_target_exposure(session, enabled=False, mode="deferred")
        assert await _discover(client, "direct") == direct

        await _set_target_exposure(session, enabled=True, mode="deferred")
        reads = AsyncMock(wraps=read_target_exposure)
        monkeypatch.setattr("umbod.core.permissions.authority.read_target_exposure", reads)
        assert await _discover(client, "direct") == {"search_tools", "execute_tool"}
        reads.assert_awaited_once()
        assert await _discover(client, "deferred") == direct
        with pytest.raises(ToolError):
            await _invoke(client, session, "direct", "read")
        assert not await _invoke(client, session, "codemode", "read")
        assert await _invoke(client, session, "deferred", "read")

        await _set_target_exposure(session, enabled=False, mode="deferred")
        assert await _discover(client, "direct") == direct
        with pytest.raises(ToolError):
            await _invoke(client, session, "deferred", "read")
        assert await _invoke(client, session, "direct", "write")
        assert session.invocations == ["read", "write"]


@pytest.mark.asyncio
async def test_code_mode_gateway_is_private_to_one_of_two_concurrent_same_group_agents(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as session:
        grants = await _snapshot(session)
        second = await session.credentials.create(
            AGENT_ADMIN, CreateAgent(display_name="Second", memberships=grants.memberships, expires_at=None),
        )
        await session.set_exposure(ProviderExposure(groups={AGENT_GROUP: Exposure(mode="direct")}))
        await _set_target_exposure(session, enabled=True, mode="code_mode")
        async with session.mcp_client() as first, Client(transport(session.app, second.token)) as other:
            visible, inherited = await gather(_discover(first, "direct"), _discover(other, "direct"))
            assert visible == {"search_tools", "execute_code"}
            assert inherited == {session.connector.route("read")}
            await _assert_search_hidden(other)
            assert not await _invoke(other, session, "codemode", "read")
            assert await _discover(first, "codemode") == inherited
            assert await _invoke(first, session, "codemode", "read")
            assert await _invoke(other, session, "direct", "read")
            assert session.invocations == ["read", "read"]


@pytest.mark.asyncio
async def test_mandatory_direct_projection_and_endpoint_scope_constrain_saved_code_route(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as session:
        await _set_target_exposure(session, enabled=True, mode="code_mode")
        routing = session.server.tool_exposure_runtime.routing
        async with session.mcp_client() as client:
            routing.replace_managed_direct(frozenset({session.connector.identity}))
            assert await _discover(client, "direct") == {session.connector.route("read")}
            await _assert_search_hidden(client)
            routing.replace_managed_direct(frozenset())
            assert await _discover(client, "direct") == {"search_tools", "execute_code"}

        scope = set_request_connector_scope("other")
        try:
            async with session.mcp_client() as scoped:
                assert await scoped.list_tools() == []
                await _assert_search_hidden(scoped)
                assert not await _invoke(scoped, session, "codemode", "read")
        finally:
            reset_request_connector_scope(scope)
        assert session.invocations == []


@pytest.mark.asyncio
async def test_unavailable_target_exposure_denies_discovery_instead_of_falling_back_to_direct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with agent_application(tmp_path, "direct") as session, session.mcp_client() as client:
        await _set_target_exposure(session, enabled=True, mode="deferred")
        with monkeypatch.context() as unavailable:
            unavailable.setattr(
                "umbod.core.permissions.authority.read_target_exposure", AsyncMock(side_effect=OSError),
            )
            with pytest.raises(MCPError):
                await client.list_tools()
            with pytest.raises(ToolError):
                await _invoke(client, session, "direct", "read")
        assert await _discover(client, "direct") == {"search_tools", "execute_tool"}
        assert session.invocations == []


@pytest.mark.asyncio
async def test_explicit_direct_removes_deployment_gateway_until_reset(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "deferred") as session, session.mcp_client() as client:
        await _set_target_exposure(session, enabled=True, mode="direct")
        assert await _discover(client, "direct") == {session.connector.route("read")}
        await _assert_search_hidden(client)
        assert await _invoke(client, session, "direct", "read")

        target = AgentGrantTarget(kind="agent", agent_id=session.agent_id)
        async with session.database.session(mode=TransactionMode.SERIALIZED_WRITE) as write:
            await replace_target_exposure_in_session(write, target, enabled=True, overrides={}, registry=DEFAULT_TARGET_REGISTRY)
        assert await _discover(client, "direct") == {"search_tools", "execute_tool"}
        assert await _invoke(client, session, "deferred", "read")


async def _snapshot(session: AgentApplication) -> ConnectorGrantSnapshot:
    auth = session.server.auth
    assert isinstance(auth, PublicManagedMultiAuth)
    token = await auth.verify_token(session.token.get_secret_value())
    assert token is not None
    credential = verified_managed_credential(auth, token)
    assert credential is not None
    return await _read_snapshot(MessageGrantReader(session.database, auth.registry), credential)


async def _read_snapshot(reader: MessageGrantReader, credential: ManagedCredential) -> ConnectorGrantSnapshot:
    _, grants = await reader.read_for_credential(credential, connectors=True, mixed=False)
    assert isinstance(grants, ConnectorGrantSnapshot)
    return grants


@dataclass(frozen=True)
class _Admission:
    database: Database
    group: GroupInstance
    credentials: AgentCredentialService
    auth: PublicManagedMultiAuth
    token: AccessToken
    credential: ManagedCredential
    reader: MessageGrantReader


@pytest_asyncio.fixture
async def admission() -> AsyncIterator[_Admission]:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        group = await register_group_instance(database, AGENT_GROUP)
        credentials = create_agent_credential_service(database, AdministratorAccess("administrators"), registry=DEFAULT_TARGET_REGISTRY)
        issued = await credentials.create(AGENT_ADMIN, CreateAgent(
            display_name="Automation", memberships=(group,), expires_at=datetime.now(UTC) + timedelta(hours=1),
        ))
        auth = create_public_managed_auth(StaticTokenVerifier(tokens={}), database, DEFAULT_IDENTITIES)
        token = await auth.verify_token(issued.token.get_secret_value())
        assert token is not None
        credential = verified_managed_credential(auth, token)
        assert credential is not None
        yield _Admission(database, group, credentials, auth, token, credential, MessageGrantReader(database, auth.registry))
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_mixed_discovery_only_degrades_after_identity_verification(
    admission: _Admission, monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader, credential = admission.reader, admission.credential
    projection = AsyncMock(side_effect=RuntimeError("connector unavailable"))
    monkeypatch.setattr("umbod.core.permissions.authority.read_capability_rows", projection)
    with pytest.raises(ConnectorProjectionUnavailable):
        await reader.read_for_credential(credential, connectors=True, mixed=False)
    projection.assert_awaited_once()

    projection.reset_mock()
    context, restricted = await reader.read_for_credential(credential, connectors=True, mixed=True)
    assert context.credential == credential and isinstance(restricted, DeniedManagedGrants)
    projection.assert_awaited_once()

    projection.reset_mock()
    assert await admission.credentials.revoke(AGENT_ADMIN, credential.target.target_id)
    with pytest.raises(InvalidManagedCredential):
        await reader.read_for_credential(credential, connectors=True, mixed=True)
    projection.assert_not_awaited()


async def _change_authority(
    admission: _Admission, snapshot: ConnectorGrantSnapshot, service: ConnectorGrantManagementService,
    change: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = admission.credential.target
    if change == "rotation":
        await admission.credentials.rotate(AGENT_ADMIN, RotateAgentCredential(
            agent_id=target.target_id, expires_at=None,
        ))
    elif change == "expiry":
        expired = datetime.now(UTC) + timedelta(days=1)
        monkeypatch.setattr(SystemCredentialClock, "now", lambda self: expired)
    elif change == "revocation":
        assert await admission.credentials.revoke(AGENT_ADMIN, target.target_id)
    elif change == "regrant":
        for status in ("disabled", "enabled"):
            await patch_group_permissions(admission.database, admission.group, ConnectorPermissionPatch(
                (), (CapabilityPermissionUpdate(TOOL, status),),
            ))
        refreshed = await _read_snapshot(admission.reader, admission.credential)
        assert refreshed.revision == snapshot.revision
        assert refreshed.capabilities == snapshot.capabilities
        assert refreshed.grant_ids(TOOL) != snapshot.grant_ids(TOOL)
    elif change == "revision":
        await service.replace(AGENT_ADMIN, target, snapshot.revision, (TOOL,))
    else:
        await admission.credentials.update(AGENT_ADMIN, UpdateAgent(
            agent_id=target.target_id, display_name="Automation", memberships=(), expected_revision=1,
        ))


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rotation", "revision", "membership", "expiry", "revocation", "regrant"])
async def test_admission_fences_message_evidence_while_exact_direct_grant_survives(
    admission: _Admission, change: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = admission.database
    service = ConnectorGrantManagementService(
        database, AdministratorAccess("administrators"), await shared_catalog(database), registry=admission.auth.registry,
    )
    await grant_permissions(database, admission.group, TOOL)
    await service.replace(AGENT_ADMIN, admission.credential.target, 0, (TOOL,))
    snapshot = await _read_snapshot(admission.reader, admission.credential)
    server = FastMCP("admission", auth=admission.auth)
    snapshots = Mock(spec=McpCallerSnapshotMiddleware)
    snapshots.human_connectors.return_value = None
    snapshots.current.return_value = None
    snapshots.connectors.return_value = snapshot
    server.caller_snapshot_middleware = snapshots
    authority = PersistedCapabilityAuthority(server, Mock(spec=CapabilityMembershipRules), ("groups",))
    assert len(snapshot.grant_ids(TOOL)) == 2
    async with database.read_session() as read:
        assert await authority.exact_grants(read, admission.token, TOOL) == ExactCapabilityGrants(
            frozenset({AGENT_GROUP}), snapshot.grant_ids(TOOL),
        )
    await _change_authority(admission, snapshot, service, change, monkeypatch)
    async with database.read_session() as read:
        assert await authority.exact_grants(read, admission.token, TOOL) is None

@pytest.mark.asyncio
async def test_only_groups_granting_a_specific_tool_affect_its_discovery_and_execution(tmp_path: Path) -> None:
    async with agent_application(tmp_path, "direct") as session, session.mcp_client() as client:
        await session.set_exposure(ProviderExposure(groups={AGENT_GROUP: Exposure(mode="deferred")}))
        await session.set_direct(
            0, ConnectorCapabilityRef(session.connector.identity, "tool", "read"),
            ConnectorCapabilityRef(session.connector.identity, "tool", "write"),
        )
        assert await _discover(client, "deferred") == {session.connector.route("read")}
        assert await _invoke(client, session, "deferred", "read")
        assert await _invoke(client, session, "direct", "write")
        with pytest.raises(ToolError):
            await _invoke(client, session, "deferred", "write")
        await session.remove_memberships()
        assert await _discover(client, "direct") == {session.connector.route("read"), session.connector.route("write")}
        assert await _invoke(client, session, "direct", "read")
        assert session.invocations == ["read", "write", "read"]


@pytest.mark.asyncio
async def test_human_and_managed_clients_share_inventory_not_ask_eligibility(tmp_path: Path) -> None:
    oauth = StaticTokenVerifier(tokens={"member": {"client_id": "member", "scopes": ["read"], "groups": [AGENT_GROUP]}})
    async with managed_application(
        tmp_path, "direct", lambda _oauth, db: create_public_managed_auth(oauth, db, DEFAULT_IDENTITIES),
    ) as session:
        identity = session.connector.identity
        session.server.group_connector_tool_permissions.grant_tool(AGENT_GROUP, identity, "read")
        await session.set_ask(ConnectorInvocationPolicyKey("sdk", identity, "read"))
        await session.refresh_policies()
        async with session.mcp_client() as managed, Client(transport(session.app, SecretStr("member"))) as human:
            agent, member = await gather(_discover(managed, "direct"), _discover(human, "direct"))
            assert not agent
            assert session.connector.route("read") in member


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "deferred", "codemode"])
async def test_ask_is_hidden_from_managed_discovery_and_gateway_execution(tmp_path: Path, mode: ExposureMode) -> None:
    async with agent_application(tmp_path, "direct") as session, session.mcp_client() as client:
        identity = session.connector.identity
        await session.set_direct(0, ConnectorCapabilityRef(identity, "tool", "write"))
        if mode != "direct":
            await _set_target_exposure(session, enabled=True, mode="code_mode" if mode == "codemode" else "deferred")
        await session.set_ask(ConnectorInvocationPolicyKey("sdk", identity, "read"))
        await session.refresh_policies()
        assert await _discover(client, mode) == {session.connector.route("write")}
        if mode == "codemode":
            assert not await _invoke(client, session, mode, "read")
        else:
            with pytest.raises(ToolError, match=r"Unknown tool|not found or not authorized"):
                await _invoke(client, session, mode, "read")
        assert await _invoke(client, session, mode, "write")
        await session.set_ask(ConnectorInvocationPolicyKey("sdk", identity, "write"))
        await session.refresh_policies()
        assert await client.list_tools() == []
        await _assert_search_hidden(client)
        assert session.invocations == ["write"]
        assert session.authorization_denials == []
        claims = await session.server.managed_sdk_provider.configured_tool_name_claims()
        assert set(claims) == {session.connector.route("read"), session.connector.route("write")}


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "deferred", "codemode"])
async def test_stale_agent_discovery_cannot_bypass_fresh_ask_denial(tmp_path: Path, mode: ExposureMode) -> None:
    async with agent_application(tmp_path, "direct") as session, session.mcp_client() as client:
        await session.set_ask(ConnectorInvocationPolicyKey("sdk", session.connector.identity, "read"))
        if mode != "direct":
            await _set_target_exposure(session, enabled=True, mode="code_mode" if mode == "codemode" else "deferred")
        assert await _discover(client, mode) == {session.connector.route("read")}
        if mode == "codemode":
            assert not await _invoke(client, session, mode, "read")
        else:
            with pytest.raises(ToolError):
                await _invoke(client, session, mode, "read")
            assert session.authorization_denials == ["read"]
        assert session.invocations == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["discovery", "invocation"])
async def test_replaced_group_after_bearer_verification_cannot_authorize_stale_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: Literal["discovery", "invocation"],
) -> None:
    replaced = False

    class ReplacingGroupReader(MessageGrantReader):
        async def read_for_credential(
            self, credential: ManagedCredential, *, connectors: bool, mixed: bool,
        ) -> MessageGrants:
            nonlocal replaced
            await patch_group_permissions(session.database, session.group, ConnectorPermissionPatch(
                connectors=(),
                capabilities=(CapabilityPermissionUpdate(ConnectorCapabilityRef(session.connector.identity, "tool", "read"), "disabled"),),
            ))
            reviews = create_action_reviews(session.database, registry=DEFAULT_TARGET_REGISTRY)
            actor = ReviewActor(subject="administrator", issuer="example")
            prepared = await reviews.prepare_workspace_group(AGENT_GROUP, 1, actor)
            assert isinstance(prepared, GroupReview)
            removed = await reviews.decide_gui(prepared.interaction_id, actor, ReviewDecision.APPROVE, operation="delete_group")
            assert isinstance(removed, GroupReview) and removed.status == "completed"
            replacement = await register_group_with_grants(
                session.database, AGENT_GROUP, (), (ConnectorCapabilityRef(session.connector.identity, "tool", "write"),),
            )
            assert replacement.instance_id != session.group.instance_id
            replaced = True
            return await super().read_for_credential(credential, connectors=connectors, mixed=mixed)

    monkeypatch.setattr("umbod.mcp.public_app.MessageGrantReader", ReplacingGroupReader)
    async with agent_application(tmp_path, "deferred") as session, session.mcp_client() as client:
        await session.set_direct(0, ConnectorCapabilityRef(session.connector.identity, "tool", "write"))
        if operation == "discovery":
            with pytest.raises(MCPError):
                await client.list_tools()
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
async def test_enabled_sdk_submission_never_accepts_agent_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    async with draft_harness(monkeypatch, surface="public") as harness:
        credentials = create_agent_credential_service(harness.database, AdministratorAccess("administrators"), registry=DEFAULT_TARGET_REGISTRY)
        issued = await credentials.create(AGENT_ADMIN, CreateAgent(
            display_name="Automation", memberships=(), expires_at=datetime.now(UTC) + timedelta(hours=1),
        ))
        await assert_submission_hidden(harness, issued.token.get_secret_value())
