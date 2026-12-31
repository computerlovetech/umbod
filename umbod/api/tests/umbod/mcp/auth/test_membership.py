import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from fastmcp import Context, FastMCP
from fastmcp.exceptions import AuthorizationError
from fastmcp.server.auth import AccessToken, StaticTokenVerifier
from fastmcp.server.dependencies import bind_request_context
from fastmcp.server.middleware import CallNext, MiddlewareContext
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.context import ServerRequestContext
from mcp.server.session import ServerSession
from pydantic import SecretStr
from starlette.requests import Request

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.umbod.mcp.auth.managed_auth import managed_auth
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import CreateAgent, PublicMcpAgentIdentity, create_agent_credential_service
from umbod.core.filesystem.activation import replace_activation
from umbod.core.groups.models import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup
from umbod.core.persistence import TransactionMode
from umbod.core.tool_exposure import Exposure, ProviderExposure
from umbod.mcp.tools.exposure import ProviderRouting
from umbod.core.callers.membership import GroupMembershipResolver
from umbod.core.credential_expiry import NeverExpires
from umbod.core.group_grants.authorization import GrantAuthorizationContext
from umbod.core.group_grants.sources import GrantSources
from umbod.core.group_grants.models import AgentGrantTarget, GrantTarget, GroupGrantTarget
from umbod.core.group_grants.registry import DEFAULT_IDENTITIES, DEFAULT_TARGET_REGISTRY, GrantTargetRegistry, ManagedCredential
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey
from umbod.core.permissions.authority import ConnectorGrantSnapshot
from umbod.core.permissions.domain import ConnectorCapabilityRef
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, create_public_managed_auth
from umbod.mcp.auth.membership import DeniedManagedGrants, McpCallerSnapshotMiddleware, MessageGrantReader, MessageGrants, discovery_capabilities, restricted_mcp_grants

_AGENT_BEARER = "umbod_agent_v1_test-bearer"
_IDENTITY = PublicMcpAgentIdentity(agent_id="1" * 32, credential_id="2" * 32, audience="umbod:mcp")


def _agent_auth() -> PublicManagedMultiAuth:
    async def verify(token: SecretStr) -> ManagedCredential:
        assert token.get_secret_value() == _AGENT_BEARER
        target = AgentGrantTarget(kind="agent", agent_id=_IDENTITY.agent_id)
        return ManagedCredential(target, _IDENTITY.credential_id, _IDENTITY.audience)

    return managed_auth(StaticTokenVerifier(tokens={}), verify)


class _UnusedMembershipRules:
    async def capture(self) -> GroupMembershipResolver:
        pytest.fail("Agent authorization must not consult upstream membership rules")


async def _dispatch_agent_call(reader: AsyncMock, *, ambient: bool = False, wrong_registry: bool = False) -> None:
    auth = _agent_auth()
    reader.registry = GrantTargetRegistry(auth.registry.adapters) if wrong_registry else auth.registry
    server = FastMCP("agent-membership-test", auth=auth)
    middleware = McpCallerSnapshotMiddleware(server, _UnusedMembershipRules(), reader)
    token = await auth.verify_token(_AGENT_BEARER)
    assert token is not None

    async def call_next(_context: MiddlewareContext[None]) -> None:
        pytest.fail("Failed grant resolution must not dispatch the MCP call")

    await _dispatch(server, middleware, token, call_next, ambient=ambient)


async def _dispatch(
    server: FastMCP, middleware: McpCallerSnapshotMiddleware, token: AccessToken,
    call_next: CallNext[None, None], *, ambient: bool,
) -> None:
    request = ServerRequestContext[None, Request](
        session=Mock(spec=ServerSession), lifespan_context=None, protocol_version="2025-06-18",
        method="tools/call", request_id=1,
        request=Request({"type": "http"} if ambient else {"type": "http", "user": AuthenticatedUser(token)}),
    )

    binding = auth_context_var.set(AuthenticatedUser(token))
    try:
        with bind_request_context(request):
            async with Context(server):
                await middleware.on_message(MiddlewareContext(message=None, method=request.method), call_next)
    finally:
        auth_context_var.reset(binding)


@pytest.mark.asyncio
async def test_connector_outage_preserves_verified_membership_for_filesystem_routing_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        await create_group_management(database).register_group(RegisterGroup(group_id="editors"))
        group = await DatabaseGroupInstanceLookup(database).find_group_instance("editors")
        assert group is not None
        credentials = create_agent_credential_service(database, AdministratorAccess("admins"), registry=DEFAULT_TARGET_REGISTRY)
        issued = await credentials.create(
            AdministratorPrincipal(memberships=("admins",)),
            CreateAgent(display_name="Editor", memberships=(group,), expires_at=NeverExpires.NEVER),
        )
        target = GrantTarget(kind="agent", target_id=issued.metadata.agent_id)
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await replace_activation(
                session, target, previous=(False, False),
                enabled=True, node_shares_enabled=False, registry=DEFAULT_TARGET_REGISTRY,
            )
        auth = create_public_managed_auth(StaticTokenVerifier(tokens={}), database, DEFAULT_IDENTITIES)
        token = await auth.verify_token(issued.token.get_secret_value())
        assert token is not None
        server = FastMCP(auth=auth)
        middleware = McpCallerSnapshotMiddleware(server, _UnusedMembershipRules(), MessageGrantReader(database, auth.registry))
        server.caller_snapshot_middleware = middleware
        policy = ProviderExposure(groups={"editors": Exposure(mode="code_mode")})
        routing = ProviderRouting(server, {
            "internal:filesystem": policy, "internal:agent-behaviour": policy, "connector:mail": policy,
        }, connector_mode="direct")
        monkeypatch.setattr("umbod.core.permissions.authority.read_capability_rows", AsyncMock(side_effect=OSError))

        async def route(_context: MiddlewareContext[None]) -> None:
            assert isinstance(restricted_mcp_grants(server, token), DeniedManagedGrants)
            assert routing.resolve("internal:filesystem", "filesystem_browse").mode == "code_mode"
            assert routing.resolve("internal:agent-behaviour", "diagnose").mode == "direct"
            assert routing.resolve("mail", "read").mode == "direct"

        await _dispatch(server, middleware, token, route, ambient=False)
        assert routing.resolve("internal:filesystem", "filesystem_browse").mode == "direct"
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_ambient_token_cannot_authorize_an_unauthenticated_wire_message() -> None:
    reader = AsyncMock(spec=MessageGrantReader)
    with pytest.raises(AuthorizationError, match="MCP request authorization is unavailable"):
        await _dispatch_agent_call(reader, ambient=True)
    reader.read_for_credential.assert_not_awaited()


@pytest.mark.asyncio
async def test_reader_from_another_registry_cannot_supply_grants() -> None:
    reader = AsyncMock(spec=MessageGrantReader)
    with pytest.raises(AuthorizationError, match="Managed capability permissions are unavailable"):
        await _dispatch_agent_call(reader, wrong_registry=True)
    reader.read_for_credential.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [ConnectionError, ValueError, RuntimeError, AuthorizationError])
async def test_agent_grant_read_failures_reject_the_call_without_retaining_private_details(
    error_type: type[Exception],
) -> None:
    reader = AsyncMock(spec=MessageGrantReader)
    reader.read_for_credential.side_effect = error_type("private grant-store details")

    with pytest.raises(AuthorizationError, match=r"^Managed capability permissions are unavailable$") as denied:
        await _dispatch_agent_call(reader)

    assert denied.value.__cause__ is None
    assert denied.value.__context__ is None


@pytest.mark.asyncio
async def test_agent_grants_are_denied_without_a_message_snapshot() -> None:
    auth = _agent_auth()
    server = FastMCP("missing-snapshot", auth=auth)
    token = await auth.verify_token(_AGENT_BEARER)
    assert token is not None
    assert isinstance(restricted_mcp_grants(server, token), DeniedManagedGrants)


@pytest.mark.asyncio
async def test_managed_discovery_binds_one_initialized_generation_without_filtering_evidence() -> None:
    auth = _agent_auth()
    server = FastMCP("policy-generation", auth=auth)
    token = await auth.verify_token(_AGENT_BEARER)
    assert token is not None
    target = GrantTarget(kind="agent", target_id=_IDENTITY.agent_id)
    context = GrantAuthorizationContext(
        credential=ManagedCredential(target, _IDENTITY.credential_id, _IDENTITY.audience),
        expires_at=NeverExpires.NEVER, sources=GrantSources(target=target, groups=()),
    )
    tool = ConnectorCapabilityRef("weather", "tool", "forecast")
    prompt = ConnectorCapabilityRef("weather", "prompt", "forecast")
    grants = ConnectorGrantSnapshot(target, 0, (tool, prompt), (), (), ())
    reader = AsyncMock(spec=MessageGrantReader)
    reader.registry = auth.registry
    reader.read_for_credential.return_value = context, grants
    middleware = McpCallerSnapshotMiddleware(server, _UnusedMembershipRules(), reader)
    server.caller_snapshot_middleware = middleware
    ask = ConnectorInvocationPolicyKey("downstream_mcp", "weather", "forecast")

    async def dispatch(expected: tuple[ConnectorCapabilityRef, ...], replacement: ConnectorInvocationPolicyKey) -> None:
        async def observe(_context: MiddlewareContext[None]) -> None:
            assert discovery_capabilities(server, token) == expected
            middleware.replace_ask_policies(frozenset({replacement}))
            await asyncio.sleep(0)
            assert discovery_capabilities(server, token) == expected
            assert restricted_mcp_grants(server, token) is grants

        await _dispatch(server, middleware, token, observe, ambient=False)
        assert discovery_capabilities(server, token) == ()

    await dispatch((), ask)
    await dispatch((prompt,), ConnectorInvocationPolicyKey("sdk", "weather", "forecast"))
    await dispatch(grants.capabilities, ask)


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [
    AgentGrantTarget(kind="agent", agent_id="3" * 32),
    GroupGrantTarget(kind="group", instance_id=_IDENTITY.agent_id),
])
async def test_snapshot_for_a_different_identity_does_not_dispatch(target: GrantTarget) -> None:
    reader = AsyncMock(spec=MessageGrantReader)
    agent = GrantTarget(kind="agent", target_id=_IDENTITY.agent_id)
    context = GrantAuthorizationContext(
        credential=ManagedCredential(agent, _IDENTITY.credential_id, _IDENTITY.audience),
        expires_at=NeverExpires.NEVER, sources=GrantSources(target=agent, groups=()),
    )
    reader.read_for_credential.return_value = context, ConnectorGrantSnapshot(
        target=target, revision=0,
        direct=(), inherited=(), memberships=(), evidence=(),
    )
    with pytest.raises(AuthorizationError, match=r"^Managed capability permissions are unavailable$"):
        await _dispatch_agent_call(reader)


@pytest.mark.asyncio
async def test_agent_grant_read_cancellation_propagates_without_dispatching_the_call() -> None:
    started = asyncio.Event()

    async def wait(credential: ManagedCredential, *, connectors: bool, mixed: bool) -> MessageGrants:
        assert credential.target.target_id == _IDENTITY.agent_id and connectors and not mixed
        started.set()
        return await asyncio.Future[MessageGrants]()

    reader = AsyncMock(spec=MessageGrantReader)
    reader.read_for_credential.side_effect = wait
    async with asyncio.TaskGroup() as tasks:
        request = tasks.create_task(_dispatch_agent_call(reader))
        await asyncio.wait_for(started.wait(), timeout=2)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert request.cancelled()


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["task", "background", "events", "wrong_server"])
async def test_skill_extension_rejects_non_foreground_or_unrelated_requests(scope: str) -> None:
    auth = _agent_auth()
    server = FastMCP("agent-extension", auth=auth)
    authorization = AsyncMock(spec=MessageGrantReader)
    middleware = McpCallerSnapshotMiddleware(server, _UnusedMembershipRules(), authorization)
    token = await auth.verify_token(_AGENT_BEARER)
    assert token is not None
    wire = ServerRequestContext[None, Request](
        session=Mock(spec=ServerSession), lifespan_context=None, protocol_version="2026-07-28",
        method="events/list" if scope == "events" else "skills/list", request_id=1,
        params={"task": {}} if scope == "task" else {},
        request=Request({"type": "http", "user": AuthenticatedUser(token)}),
    )
    active_server = FastMCP("other", auth=auth) if scope == "wrong_server" else server
    with bind_request_context(wire):
        async with Context(active_server, task_id="job" if scope == "background" else None):
            with pytest.raises(AuthorizationError, match="MCP request authorization is unavailable"):
                async with middleware.skills_scope(wire, "skills/list"):
                    pytest.fail("A non-foreground or unrelated request reached the Skills provider")
    authorization.read_for_credential.assert_not_awaited()
