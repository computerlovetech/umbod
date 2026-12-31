import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, Mock

import pytest
from fastmcp import Context, FastMCP
from fastmcp.exceptions import AuthorizationError
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.azure import AzureProvider
from fastmcp.server.dependencies import bind_request_context, get_access_token
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.context import ServerRequestContext
from mcp.server.session import ServerSession
from mcp.shared.exceptions import MCPError
from starlette.requests import Request

from umbod.core.callers import AuthenticationProvenance, CallerSnapshot, LegacyGroupClaimPolicy
from umbod.core.callers.membership import (
    UNAVAILABLE_GROUP_MEMBERSHIP, GroupMembershipResolver, ProviderGroupOverrides, ProviderMembershipClaim,
)
from umbod.core.group_grants.registry import DEFAULT_IDENTITIES
from umbod.core.persistence import Database
from umbod.mcp.auth.agent_tokens import PublicManagedMultiAuth, create_public_managed_auth
from umbod.mcp.auth.caller import authentication_provenance_for_token
from umbod.mcp.auth.group_scope import OneMcpGroup
from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware, MessageGrantReader, capture_mcp_caller
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken
from umbod.mcp.events.readers import event_errors
from umbod.mcp.events.subscriber import SubscriberIdentity


def _rules(*groups: str) -> GroupMembershipResolver:
    return GroupMembershipResolver(ProviderGroupOverrides(
        provider_claim=ProviderMembershipClaim(issuer="issuer", claim="groups"),
        targets_by_value={"external": groups},
    ))


class _Memberships:
    def __init__(self) -> None:
        self.rules = _rules("one", "two")

    async def capture(self) -> GroupMembershipResolver:
        return self.rules


class _Replica:
    def __init__(self, *, composite: bool = False) -> None:
        provider = AzureProvider(
            client_id="client", client_secret="client-secret", tenant_id="tenant", required_scopes=["read"],
            base_url="https://server.example",
        )
        auth = create_public_managed_auth(provider, Mock(spec=Database), DEFAULT_IDENTITIES) if composite else provider
        self.server = FastMCP("events", auth=auth)
        self.server.permission_group_claim = "groups"
        self.memberships = _Memberships()
        self.snapshots = McpCallerSnapshotMiddleware(self.server, self.memberships, Mock(spec=MessageGrantReader))
        self.server.caller_snapshot_middleware = self.snapshots
        self.identity = SubscriberIdentity(self.snapshots)

    async def subscribe(self, group: str) -> AccessToken:
        token = GroupScopedAccessToken(
            token="private", client_id="client", scopes=["read"], group_scope=OneMcpGroup(kind="one", group_id=group),
            claims={"iss": "issuer", "sub": "subject", "groups": ["external"], "umbod:event-subscriber": {"scope": {"kind": "all"}}},
        )
        auth = self.server.auth
        if isinstance(auth, PublicManagedMultiAuth):
            upstream = AsyncMock(return_value=token)
            with pytest.MonkeyPatch.context() as monkeypatch:
                monkeypatch.setattr(auth.server, "verify_token", upstream)
                verified_token = await auth.verify_token(token.token)
            upstream.assert_awaited_once_with(token.token)
            assert isinstance(verified_token, GroupScopedAccessToken)
            token = verified_token
        request = Request({"type": "http", "user": AuthenticatedUser(token)})
        context = ServerRequestContext[object, Request](
            session=Mock(spec=ServerSession), lifespan_context=None, protocol_version="2026-07-28",
            method="events/subscribe", request=request, request_id=1,
        )
        with bind_request_context(context):
            async with Context(self.server), self.identity.foreground(context), self.identity.reader():
                verified = get_access_token()
                assert verified is not None
                serialized = verified.model_dump(mode="json", exclude={"token"})
            assert get_access_token() is token
        assert "private" not in str(serialized)
        return AccessToken.model_validate({**serialized, "token": ""})

    async def read_groups(self, token: AccessToken) -> tuple[str, ...]:
        with _as_subscriber(token), event_errors():
            async with self.identity.reader():
                snapshot = self.snapshots.current(token)
                assert isinstance(snapshot, CallerSnapshot)
                assert capture_mcp_caller(self.server, token, ("groups",), LegacyGroupClaimPolicy.RUNTIME) is snapshot
            assert self.snapshots.current(token) is None
            return snapshot.groups.group_ids


@contextmanager
def _as_subscriber(token: AccessToken) -> Iterator[None]:
    binding = auth_context_var.set(AuthenticatedUser(token))
    try:
        yield
    finally:
        auth_context_var.reset(binding)


@pytest.mark.asyncio
async def test_same_principal_subscriptions_retain_independent_scopes_on_another_replica() -> None:
    source = _Replica()
    first, second = await asyncio.gather(source.subscribe("one"), source.subscribe("two"))
    sender = _Replica()
    assert await asyncio.gather(sender.read_groups(first), sender.read_groups(second)) == [("one",), ("two",)]


@pytest.mark.asyncio
async def test_serialized_composite_identity_is_scoped_to_delivery_not_foreground_oauth() -> None:
    token = await _Replica(composite=True).subscribe("one")
    sender = _Replica(composite=True)
    assert authentication_provenance_for_token(sender.server.auth, token) is AuthenticationProvenance.UNAVAILABLE
    with pytest.raises(AuthorizationError, match="MCP request authorization is unavailable"):
        sender.snapshots.event_authentication(token)
    assert await sender.read_groups(token) == ("one",)
    with pytest.raises(MCPError) as denied:
        await sender.read_groups(token.model_copy(update={"original_client_id": "other"}))
    assert denied.value.error.code == -32024
    assert sender.snapshots.current(token) is None


@pytest.mark.asyncio
async def test_worker_rechecks_membership_after_unavailability_and_denies_loss_of_selected_group() -> None:
    replica = _Replica()
    token = await replica.subscribe("one")
    replica.memberships.rules = UNAVAILABLE_GROUP_MEMBERSHIP
    with pytest.raises(MCPError) as unavailable:
        await replica.read_groups(token)
    assert unavailable.value.error.code == -32603
    replica.memberships.rules = _rules("two")
    with pytest.raises(MCPError) as denied:
        await replica.read_groups(token)
    assert denied.value.error.code == -32024


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [{"client_id": "other"}, {"expires_at": 1}, {"token": "unrelated"}])
async def test_invalid_subscriber_cannot_obtain_a_snapshot(changes: dict[str, object]) -> None:
    replica = _Replica()
    token = await replica.subscribe("one")
    with pytest.raises(MCPError) as denied:
        await replica.read_groups(token.model_copy(update=changes))
    assert denied.value.error.code == -32024


@pytest.mark.asyncio
async def test_child_task_cannot_inherit_the_delivery_snapshot() -> None:
    replica = _Replica()
    token = await replica.subscribe("one")

    async def inherited_caller() -> bool:
        return replica.snapshots.current(token) is not None

    with _as_subscriber(token):
        async with replica.identity.reader():
            assert not await asyncio.create_task(inherited_caller())


@pytest.mark.asyncio
async def test_empty_token_without_server_metadata_is_not_a_subscriber() -> None:
    replica = _Replica()
    token = AccessToken(token="", client_id="client", scopes=[], claims={"iss": "issuer", "sub": "subject"})
    with pytest.raises(MCPError) as denied:
        await replica.read_groups(token)
    assert denied.value.error.code == -32024
