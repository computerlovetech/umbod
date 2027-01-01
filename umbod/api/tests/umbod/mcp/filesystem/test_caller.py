from unittest.mock import Mock

import pytest
from fastmcp import Client, FastMCP
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.providers.google import GoogleProvider

from umbod.config import AppConfig
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.logging import create_application_failure_signal
from umbod.mcp.auth.factory import MCPAuthProviderFactory
from umbod.mcp.filesystem.caller import configure_filesystem_identity
from umbod.core.callers import AuthenticationProvenance, UnavailableSubject
from umbod.core.filesystem.authorization import ResolvedIdentity, UnresolvedIdentity, VerifiedIdentityResolver
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.mcp.auth.local_test_auth import SingleTestUserOAuthProvider
from umbod.mcp.filesystem import (
    CurrentFilesystemCallerCapture,
    RuntimeFilesystemGroupClaimFields,
    StaticFilesystemGroupClaimFields,
    register_filesystem_tools,
)
from umbod.mcp.filesystem.ports import FilesystemCallerCapture
from umbod.mcp.tools import McpObservedToolRegistrar
from umbod.mcp.listeners import create_mcp_signals
from umbod.mcp.signals import McpInvocationPublisher
from .conftest import FilesystemState


@pytest.fixture
def upstream_provider() -> GoogleProvider:
    return GoogleProvider(
        client_id="client", client_secret="secret", base_url="https://umbod.test",
        jwt_signing_key="filesystem-test-signing-key",
    )


def access_token() -> AccessToken:
    return AccessToken(
        token="accepted", client_id="client", scopes=[],
        claims={
            "iss": "https://issuer", "sub": " exact-subject ",
            "active": ["writers", "writers"], "fallback": ["wrong"],
        },
    )


@pytest.mark.asyncio
async def test_verified_caller_without_message_snapshot_retains_identity_but_not_groups(
    monkeypatch: pytest.MonkeyPatch, upstream_provider: GoogleProvider,
) -> None:
    source = Mock(return_value=access_token())
    monkeypatch.setattr("umbod.mcp.filesystem.caller.get_access_token", source)
    state = InMemoryGroupConnectorToolPermissions(group_claim_fields=("active",))
    server = FastMCP(auth=upstream_provider)
    capture: FilesystemCallerCapture = CurrentFilesystemCallerCapture(
        server, RuntimeFilesystemGroupClaimFields(state)
    )
    snapshot = capture.capture()
    identity = await VerifiedIdentityResolver().resolve(snapshot)
    assert isinstance(identity, ResolvedIdentity)
    assert identity.user.issuer == "https://issuer"
    assert identity.user.id == " exact-subject "
    assert not identity.groups
    assert snapshot.caller.authentication == AuthenticationProvenance.UPSTREAM_VERIFIED
    source.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("mismatch", ["provider", "issuer", "subject", "raw", "unissued", "missing"])
async def test_local_filesystem_only_maps_matching_oauth_sessions(
    monkeypatch: pytest.MonkeyPatch, mismatch: str,
) -> None:
    settings = AppConfig()
    provider = MCPAuthProviderFactory().create(settings)
    assert isinstance(provider, SingleTestUserOAuthProvider)
    provider.access_tokens["issued"] = AccessToken(token="issued", client_id="client", scopes=[])
    session = await provider.verify_token("issued")
    assert session is not None
    bearer = settings.mcp.test_bearer_token
    if mismatch == "provider":
        settings.mcp.test_bearer_token = "another-configured-bearer"
    callers, resolver = configure_filesystem_identity(
        settings, FastMCP(auth=provider), StaticFilesystemGroupClaimFields("groups"), registry=DEFAULT_TARGET_REGISTRY,
    )
    source = Mock(return_value={
        "provider": session,
        "issuer": session.model_copy(update={"claims": {**session.claims, "iss": "https://other.example"}}),
        "subject": session.model_copy(update={"claims": {**session.claims, "sub": "other"}}),
        "raw": await provider.verify_token(bearer),
        "unissued": session.model_copy(update={"token": "unknown"}),
        "missing": None,
    }[mismatch])
    monkeypatch.setattr("umbod.mcp.filesystem.caller.get_access_token", source)
    assert isinstance(await resolver.resolve(callers.capture()), UnresolvedIdentity)
    source.assert_called_once_with()


def test_absent_runtime_state_uses_configured_claim_for_local_callers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("umbod.mcp.filesystem.caller.get_access_token", access_token)
    capture: FilesystemCallerCapture = CurrentFilesystemCallerCapture(
        FastMCP(), StaticFilesystemGroupClaimFields("fallback")
    )
    assert capture.capture().groups.group_ids == ("wrong",)


def test_active_runtime_claim_fields_are_not_frozen_at_registration_for_local_callers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("umbod.mcp.filesystem.caller.get_access_token", access_token)
    state = InMemoryGroupConnectorToolPermissions(group_claim_fields=("active",))
    capture: FilesystemCallerCapture = CurrentFilesystemCallerCapture(
        FastMCP(), RuntimeFilesystemGroupClaimFields(state)
    )
    state.group_claim_fields = ("fallback",)
    assert capture.capture().groups.group_ids == ("wrong",)


def test_no_token_is_explicitly_unavailable(
    monkeypatch: pytest.MonkeyPatch, upstream_provider: GoogleProvider,
) -> None:
    monkeypatch.setattr("umbod.mcp.filesystem.caller.get_access_token", lambda: None)
    capture: FilesystemCallerCapture = CurrentFilesystemCallerCapture(
        FastMCP(auth=upstream_provider), StaticFilesystemGroupClaimFields("fallback")
    )
    snapshot = capture.capture()
    assert snapshot.caller.authentication == AuthenticationProvenance.UNAVAILABLE
    assert isinstance(snapshot.caller.subject, UnavailableSubject)


@pytest.mark.parametrize("provider,expected", [
    (None, AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED),
    (object.__new__(SingleTestUserOAuthProvider), AuthenticationProvenance.LOCAL_TEST),
])
def test_claims_cannot_promote_unverified_provider(
    monkeypatch: pytest.MonkeyPatch, provider: object, expected: AuthenticationProvenance,
) -> None:
    server = FastMCP()
    server.auth = provider
    monkeypatch.setattr("umbod.mcp.filesystem.caller.get_access_token", access_token)
    capture: FilesystemCallerCapture = CurrentFilesystemCallerCapture(server, StaticFilesystemGroupClaimFields("active"))
    assert capture.capture().caller.authentication == expected


@pytest.mark.asyncio
async def test_each_tool_invocation_captures_exactly_one_current_token(
    filesystem_state: FilesystemState, monkeypatch: pytest.MonkeyPatch,
    upstream_provider: GoogleProvider,
) -> None:
    application_failures = create_application_failure_signal()
    token = access_token()
    token.claims["sub"] = "alice"
    source = Mock(return_value=token)
    monkeypatch.setattr("umbod.mcp.filesystem.caller.get_access_token", source)
    server = FastMCP(auth=upstream_provider)
    register_filesystem_tools(
        McpObservedToolRegistrar(server, McpInvocationPublisher(create_mcp_signals(Mock(), filesystem_state.metrics, Mock(), application_failures=application_failures))),
        CurrentFilesystemCallerCapture(server, StaticFilesystemGroupClaimFields("active")),
        filesystem_state.services,
        filesystem_state.visibility, filesystem_state.approval,
    )
    assert source.call_count == 0
    async with Client(server) as client:
        home = await client.call_tool("filesystem_browse", {"operation": "home"})
        root = home.structured_content["result"]["node"]["id"]
        node = (await client.call_tool("create_filesystem_file", {
            "parent_id": root, "name": "empty",
            "metadata": {"content_type": {}, "attributes": {}},
        })).data
        await client.call_tool("get_filesystem_node", {"node_id": str(node.id)})
        await client.call_tool("list_filesystem_children", {"parent_id": root})
        await client.call_tool("create_filesystem_directory", {
            "parent_id": root, "name": "directory",
            "metadata": {"content_type": {}, "attributes": {}},
        })
    assert source.call_count == 5
