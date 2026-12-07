import asyncio
from unittest.mock import Mock
from uuid import UUID

import pytest
from fastmcp import Context, FastMCP
from fastmcp.exceptions import AuthorizationError
from fastmcp.server.auth import StaticTokenVerifier
from fastmcp.server.dependencies import bind_request_context
from fastmcp.server.middleware import MiddlewareContext
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.context import ServerRequestContext
from mcp.server.session import ServerSession
from pydantic import SecretStr

from umbod.core.agent_tokens import PublicMcpAgentIdentity
from umbod.core.callers.membership import GroupMembershipResolver
from umbod.core.groups import GroupInstance, GroupInstanceId
from umbod.core.permissions.domain import GroupPermissionSet
from umbod.core.permissions.ports import GroupInstancePermissionReader
from umbod.mcp.auth.agent_tokens import create_public_agent_auth
from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware

_AGENT_BEARER = "umbod_agent_v1_test-bearer"
_GROUP = GroupInstance(group_id="internal", instance_id=GroupInstanceId(UUID(int=2).hex))


class _AgentVerifier:
    async def verify_for_public_mcp(self, token: SecretStr) -> PublicMcpAgentIdentity:
        assert token.get_secret_value() == _AGENT_BEARER
        return PublicMcpAgentIdentity(
            agent_id="1" * 32, group_id=_GROUP.group_id, group_instance_id=_GROUP.instance_id, audience="umbod:mcp",
        )


class _UnusedMembershipRules:
    async def capture(self) -> GroupMembershipResolver:
        pytest.fail("Agent authorization must not consult upstream membership rules")


class _FailingGrantReader:
    def __init__(self, error: Exception) -> None:
        self._error = error

    async def read_for_group_instance(self, group: GroupInstance) -> GroupPermissionSet:
        assert group == _GROUP
        raise self._error


class _WaitingGrantReader:
    def __init__(self, started: asyncio.Event) -> None:
        self._started = started

    async def read_for_group_instance(self, group: GroupInstance) -> GroupPermissionSet:
        assert group == _GROUP
        self._started.set()
        return await asyncio.Future[GroupPermissionSet]()


async def _dispatch_agent_call(reader: GroupInstancePermissionReader) -> None:
    auth = create_public_agent_auth(StaticTokenVerifier(tokens={}), _AgentVerifier())
    server = FastMCP("agent-membership-test", auth=auth)
    middleware = McpCallerSnapshotMiddleware(server, _UnusedMembershipRules(), reader)
    token = await auth.verify_token(_AGENT_BEARER)
    assert token is not None
    request = ServerRequestContext[None, None](
        session=Mock(spec=ServerSession), lifespan_context=None, protocol_version="2025-06-18",
        method="tools/call", request_id=1,
    )

    async def call_next(_context: MiddlewareContext[None]) -> None:
        pytest.fail("Failed grant resolution must not dispatch the MCP call")

    binding = auth_context_var.set(AuthenticatedUser(token))
    try:
        with bind_request_context(request):
            async with Context(server):
                await middleware.on_message(MiddlewareContext(message=None, method=request.method), call_next)
    finally:
        auth_context_var.reset(binding)


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [ConnectionError, ValueError, RuntimeError, AuthorizationError])
async def test_agent_grant_read_failures_reject_the_call_without_retaining_private_details(
    error_type: type[Exception],
) -> None:
    reader = _FailingGrantReader(error_type("private grant-store details"))

    with pytest.raises(AuthorizationError, match=r"^Agent capability permissions are unavailable$") as denied:
        await _dispatch_agent_call(reader)

    assert denied.value.__cause__ is None
    assert denied.value.__context__ is None


@pytest.mark.asyncio
async def test_agent_grant_read_cancellation_propagates_without_dispatching_the_call() -> None:
    started = asyncio.Event()
    async with asyncio.TaskGroup() as tasks:
        request = tasks.create_task(_dispatch_agent_call(_WaitingGrantReader(started)))
        await asyncio.wait_for(started.wait(), timeout=2)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert request.cancelled()
