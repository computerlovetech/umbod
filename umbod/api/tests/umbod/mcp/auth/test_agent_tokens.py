from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest
from fastmcp import Context, FastMCP
from fastmcp.server.auth import AccessToken, AuthProvider, MultiAuth
from fastmcp.server.auth.auth import TokenVerificationError
from fastmcp.server.auth.providers.google import GoogleProvider
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from pydantic import SecretStr
from starlette.testclient import TestClient

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.umbod.core.permissions.connector_grants.service_target import ServiceAdapter
from tests.umbod.mcp.auth.managed_auth import managed_auth as _auth
from umbod.core.administrator.access import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.credential_expiry import NeverExpires
from umbod.core.agent_tokens import CreateAgent, PublicMcpAgentIdentity, create_agent_credential_service
from umbod.core.callers import AuthenticationProvenance, CallerContext, UnavailableSubject
from umbod.core.group_grants import AgentGrantTarget, GrantTarget
from umbod.core.group_grants.registry import (
    DEFAULT_TARGET_REGISTRY,
    DEFAULT_IDENTITIES, BearerBinding, IdentityRegistration, IdentityRegistrations, ManagedCredential,
)
from umbod.core.usage.models import UnavailableUsageOwner
from umbod.mcp.administrator.principal import current_administrator_principal
from umbod.mcp.auth.agent_tokens import (
    create_public_managed_auth,
    effective_oauth_provider,
    is_managed_access_token,
    verified_managed_credential,
)
from umbod.mcp.auth.caller import authentication_provenance_for_token, get_caller_context
from umbod.mcp.logging.audit.event import (
    McpAuditActivityType, McpAuditCorrelation, McpAuditEvent, McpAuditSuccess, McpServerAuditTarget,
)
from umbod.mcp.logging.audit.formatting import StructuredMcpAuditFormatter
from umbod.mcp.logging.audit.identity import McpAuditIdentityAdapter, audit_identity_from_invocation_actor
from umbod.mcp.signals.events import McpInvocationActor

_AGENT_BEARER = "umbod_agent_v1_test-bearer"
_INVALID_AGENT_BEARER = "umbod_agent_v1_invalid"
_AGENT_ID = "1" * 32
_HUMAN_BEARER = "verified-oauth"
_UNSCOPED_BEARER = "verified-oauth-without-scopes"
_SPOOFED_CLIENT_ID = '["umbod-public-agent","agent-client",null,null]'
_HUMAN_CLAIMS = {
    "sub": "human", "agent_id": _AGENT_ID, "group_id": "internal",
    "iss": "https://accounts.google.com", "groups": ["administrators"],
}
_ACCEPT = {"Accept": "application/json, text/event-stream"}
_CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_caller", "arguments": {}}}


@pytest.fixture
def agent_identity() -> PublicMcpAgentIdentity:
    return PublicMcpAgentIdentity(
        agent_id=_AGENT_ID,
        credential_id="2" * 32,
        audience="umbod:mcp",
    )


@pytest.fixture
def verifier(agent_identity: PublicMcpAgentIdentity) -> AsyncMock:
    async def verify(token: SecretStr) -> ManagedCredential | None:
        if token.get_secret_value() != _AGENT_BEARER:
            return None
        target = AgentGrantTarget(kind="agent", agent_id=agent_identity.agent_id)
        return ManagedCredential(target, agent_identity.credential_id, agent_identity.audience)

    return AsyncMock(side_effect=verify)


@pytest.fixture
def oauth(monkeypatch: pytest.MonkeyPatch) -> GoogleProvider:
    provider = GoogleProvider(
        client_id="agent-auth-test.apps.googleusercontent.com",
        client_secret="test-only-secret",
        base_url="https://umbod.example.test",
        jwt_signing_key="a" * 32,
        required_scopes=["openid", "email"],
        valid_scopes=["openid", "email", "profile"],
    )

    async def verify(token: str) -> AccessToken:
        assert token not in {_AGENT_BEARER, _INVALID_AGENT_BEARER}, "Reserved bearer reached OAuth"
        return AccessToken(
            token=token,
            client_id=_SPOOFED_CLIENT_ID,
            scopes=provider.required_scopes if token == _HUMAN_BEARER else [],
            claims=_HUMAN_CLAIMS,
            subject="human",
        )

    monkeypatch.setattr(provider, "verify_token", AsyncMock(side_effect=verify))
    return provider


def _service(binding: BearerBinding) -> IdentityRegistration:
    return IdentityRegistration(ServiceAdapter().registration(), binding)


def _server(provider: AuthProvider) -> FastMCP:
    server = FastMCP("public-agent-auth-test", auth=provider)

    @server.tool(name="get_caller")
    def caller() -> CallerContext:
        return get_caller_context(server)

    return server


@pytest.mark.asyncio
async def test_public_auth_preserves_oauth_source_and_rejects_client_id_and_claim_spoofs(
    oauth: GoogleProvider, verifier: AsyncMock,
) -> None:
    auth = _auth(oauth, verifier)
    token = await auth.verify_token(_HUMAN_BEARER)

    assert isinstance(auth, MultiAuth)
    assert token is not None
    assert token.original_client_id == _SPOOFED_CLIENT_ID
    assert token.claims == _HUMAN_CLAIMS
    assert token.scopes == oauth.required_scopes
    assert effective_oauth_provider(auth, token) is oauth
    assert authentication_provenance_for_token(auth, token) is AuthenticationProvenance.UPSTREAM_VERIFIED
    assert not is_managed_access_token(auth, token)
    assert verified_managed_credential(auth, token) is None
    verifier.assert_not_awaited()


@pytest.mark.asyncio
async def test_qualified_oauth_identity_is_not_transferable_between_issuers_or_restored_from_claims(
    oauth: GoogleProvider, verifier: AsyncMock,
) -> None:
    auth = _auth(oauth, verifier)
    token = await auth.verify_token(_HUMAN_BEARER)
    assert token is not None
    other = _auth(oauth, verifier)
    restored = AccessToken.model_validate_json(token.model_dump_json())
    assert authentication_provenance_for_token(other, token) is AuthenticationProvenance.UNAVAILABLE
    assert authentication_provenance_for_token(auth, token.model_copy()) is AuthenticationProvenance.UNAVAILABLE
    assert authentication_provenance_for_token(auth, restored) is AuthenticationProvenance.UNAVAILABLE
    assert authentication_provenance_for_token(auth, token) is AuthenticationProvenance.UPSTREAM_VERIFIED


@pytest.mark.asyncio
async def test_injected_multi_auth_keeps_existing_deployment_provenance(oauth: GoogleProvider) -> None:
    auth = MultiAuth(server=oauth)
    token = await auth.verify_token(_HUMAN_BEARER)

    assert token is not None
    assert authentication_provenance_for_token(auth, token) is AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED
    assert verified_managed_credential(auth, token) is None


@pytest.mark.asyncio
async def test_public_credential_carries_typed_identity_and_only_required_transport_scopes(
    oauth: GoogleProvider, verifier: AsyncMock, agent_identity: PublicMcpAgentIdentity,
) -> None:
    auth = _auth(oauth, verifier)
    token = await auth.verify_token(_AGENT_BEARER)

    assert token is not None
    target = AgentGrantTarget(kind="agent", agent_id=agent_identity.agent_id)
    assert verified_managed_credential(auth, token) == ManagedCredential(
        target, agent_identity.credential_id, agent_identity.audience,
    )
    assert token.original_client_id == _AGENT_ID
    assert token.client_id == f'["umbod-public-agent","{_AGENT_ID}",null,null]'
    assert verified_managed_credential(_auth(oauth, verifier), token) is None
    assert authentication_provenance_for_token(auth, token) is AuthenticationProvenance.MANAGED_CREDENTIAL
    assert effective_oauth_provider(auth, token) is None
    assert token.scopes == oauth.required_scopes != oauth.scopes_supported
    assert token.claims == {}
    assert token.subject is None
    assert _AGENT_BEARER not in repr(token)
    assert _AGENT_BEARER not in token.model_dump_json()
    assert not is_managed_access_token(oauth, token)
    oauth.verify_token.assert_not_awaited()


@pytest.mark.asyncio
async def test_qualified_agent_source_survives_framework_token_serialization_without_identity(
    oauth: GoogleProvider, verifier: AsyncMock,
) -> None:
    auth = _auth(oauth, verifier)
    token = await auth.verify_token(_AGENT_BEARER)
    assert token is not None

    restored = AccessToken.model_validate_json(token.model_dump_json())
    restored.claims.update(_HUMAN_CLAIMS, target_kind="agent", target_id=_AGENT_ID)
    with auth_context_var.set(AuthenticatedUser(restored)):
        identity = McpAuditIdentityAdapter().identity_from_request(Mock(fastmcp=Mock(auth=auth), request_context=None))
    assert identity.actor.authenticated_user_id is None
    assert identity.client.attributes == {}

    assert is_managed_access_token(auth, restored)
    assert verified_managed_credential(auth, restored) is None
    assert authentication_provenance_for_token(auth, restored) is AuthenticationProvenance.MANAGED_CREDENTIAL
    assert effective_oauth_provider(auth, restored) is None


@pytest.mark.asyncio
async def test_invalid_reserved_bearer_never_reaches_oauth(oauth: GoogleProvider, verifier: AsyncMock) -> None:
    auth = _auth(oauth, verifier)

    assert await auth.verify_token(_INVALID_AGENT_BEARER) is None
    oauth.verify_token.assert_not_awaited()
    verifier.assert_awaited_once_with(SecretStr(_INVALID_AGENT_BEARER))


def test_invalid_bearer_verifier_fails_during_composition(oauth: GoogleProvider, verifier: AsyncMock) -> None:
    extension = _service(BearerBinding("service", Mock(), Mock(return_value=None), False))
    with pytest.raises(ValueError, match="Invalid managed bearer verifier"):
        _auth(oauth, verifier, extension)


@pytest.mark.parametrize("source", ["", "umbod-public-agent", "umbod-public-oauth"])
def test_managed_sources_must_be_distinct_and_nonempty(source: str) -> None:
    with pytest.raises(ValueError, match="managed bearer source"):
        IdentityRegistrations((*DEFAULT_IDENTITIES.entries, _service(BearerBinding(source, Mock(), Mock(), False))))


@pytest.mark.asyncio
async def test_multiple_matches_deny_before_any_verifier_runs(oauth: GoogleProvider, verifier: AsyncMock) -> None:
    other_verifier = AsyncMock()
    binding = BearerBinding("other", lambda raw: raw == _AGENT_BEARER, Mock(return_value=other_verifier), False)
    auth = _auth(oauth, verifier, _service(binding))

    assert await auth.verify_token(_AGENT_BEARER) is None
    verifier.assert_not_awaited()
    other_verifier.assert_not_awaited()
    oauth.verify_token.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_recognition_does_not_attempt_oauth(oauth: GoogleProvider, verifier: AsyncMock) -> None:
    binding = BearerBinding("other", Mock(side_effect=RuntimeError(_AGENT_BEARER)), Mock(), False)
    auth = _auth(oauth, verifier, _service(binding))

    with pytest.raises(TokenVerificationError, match=r"^Credential verification unavailable$"):
        await auth.verify_token(_AGENT_BEARER)
    oauth.verify_token.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["kind", "credential_id", "audience"])
async def test_inconsistent_verifier_evidence_never_falls_through_to_oauth(
    oauth: GoogleProvider, verifier: AsyncMock, invalid: str,
) -> None:
    adapter = ServiceAdapter()
    kind = "agent" if invalid == "kind" else adapter.kind
    target = GrantTarget(kind=kind, target_id=_AGENT_ID)
    credential = ManagedCredential(target, adapter.credential_id, "umbod:mcp")
    if invalid != "kind":
        credential = replace(credential, **{invalid: "invalid"})
    verify = AsyncMock(return_value=credential)
    binding = BearerBinding("service", lambda raw: raw == "service-token", Mock(return_value=verify), False)
    auth = _auth(oauth, verifier, IdentityRegistration(adapter.registration(), binding))

    assert await auth.verify_token("service-token") is None
    verify.assert_awaited_once_with(SecretStr("service-token"))
    oauth.verify_token.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["copy", "source", "target", "original"])
async def test_rewritten_tokens_remain_restricted_without_identity(
    oauth: GoogleProvider, verifier: AsyncMock, change: str,
) -> None:
    auth = _auth(oauth, verifier)
    token = await auth.verify_token(_AGENT_BEARER)
    assert token is not None
    match change:
        case "copy":
            token = token.model_copy()
        case "source":
            token.client_id = token.client_id.replace("umbod-public-agent", "umbod-public-oauth")
        case "target":
            token.client_id = token.client_id.replace(_AGENT_ID, "3" * 32)
        case "original":
            token.original_client_id = "3" * 32

    assert verified_managed_credential(auth, token) is None
    assert is_managed_access_token(auth, token)
    assert effective_oauth_provider(auth, token) is None


def test_public_http_rejects_agent_verification_failure_without_oauth_or_details(
    oauth: GoogleProvider, verifier: AsyncMock,
) -> None:
    private_detail = "private group storage diagnostic"
    verifier.side_effect = RuntimeError(private_detail)
    auth = _auth(oauth, verifier)

    with TestClient(
        _server(auth).http_app(stateless_http=True),
        base_url="https://umbod.example.test",
        raise_server_exceptions=False,
    ) as client:
        response = client.post(
            "/mcp", headers={**_ACCEPT, "Authorization": f"Bearer {_AGENT_BEARER}"}, json=_CALL,
        )

    assert response.status_code == 500
    assert private_detail not in response.text
    assert _AGENT_BEARER not in response.text
    oauth.verify_token.assert_not_awaited()
    verifier.assert_awaited_once_with(SecretStr(_AGENT_BEARER))


@pytest.mark.parametrize("client_id", ["unqualified", '["other","client",null,null]', '["umbod-public-oauth"]'])
def test_unknown_composite_source_does_not_fall_back_to_human_claims(
    oauth: GoogleProvider, verifier: AsyncMock, client_id: str,
) -> None:
    auth = _auth(oauth, verifier)
    token = AccessToken(token=_HUMAN_BEARER, client_id=client_id, scopes=oauth.required_scopes, claims=_HUMAN_CLAIMS)

    assert authentication_provenance_for_token(auth, token) is AuthenticationProvenance.UNAVAILABLE
    assert effective_oauth_provider(auth, token) is None
    assert not is_managed_access_token(auth, token)


def test_public_auth_delegates_oauth_routes_metadata_and_challenge(
    oauth: GoogleProvider, verifier: AsyncMock,
) -> None:
    auth = _auth(oauth, verifier)
    assert [(route.path, route.methods) for route in auth.get_routes("/mcp")] == [
        (route.path, route.methods) for route in oauth.get_routes("/mcp")
    ]
    assert [route.path for route in auth.get_well_known_routes("/mcp")] == [
        route.path for route in oauth.get_well_known_routes("/mcp")
    ]
    paths = [route.path for route in oauth.get_routes("/mcp") if route.path.startswith("/.well-known/")]
    assert paths

    with (
        TestClient(_server(oauth).http_app(stateless_http=True), base_url="https://umbod.example.test") as direct,
        TestClient(_server(auth).http_app(stateless_http=True), base_url="https://umbod.example.test") as composite,
    ):
        for path in paths:
            expected = direct.get(path)
            observed = composite.get(path)
            assert observed.status_code == expected.status_code == 200, path
            assert observed.json() == expected.json()
        expected = direct.post("/mcp", headers=_ACCEPT, json=_CALL)
        observed = composite.post("/mcp", headers=_ACCEPT, json=_CALL)
        assert observed.status_code == expected.status_code == 401
        assert observed.headers["www-authenticate"] == expected.headers["www-authenticate"]


def test_public_http_keeps_oauth_scope_gate_but_admits_verified_agent(
    oauth: GoogleProvider, verifier: AsyncMock,
) -> None:
    auth = _auth(oauth, verifier)

    with TestClient(_server(auth).http_app(stateless_http=True, json_response=True)) as client:
        unscoped = client.post("/mcp", headers={**_ACCEPT, "Authorization": f"Bearer {_UNSCOPED_BEARER}"}, json=_CALL)
        scoped = client.post("/mcp", headers={**_ACCEPT, "Authorization": f"Bearer {_HUMAN_BEARER}"}, json=_CALL)
        agent = client.post("/mcp", headers={**_ACCEPT, "Authorization": f"Bearer {_AGENT_BEARER}"}, json=_CALL)

    assert unscoped.status_code == 403
    assert scoped.status_code == agent.status_code == 200
    assert scoped.json()["result"]["structuredContent"]["authentication"] == AuthenticationProvenance.UPSTREAM_VERIFIED
    assert agent.json()["result"]["structuredContent"] == CallerContext(
        authentication=AuthenticationProvenance.MANAGED_CREDENTIAL,
        subject=UnavailableSubject(kind="unavailable"),
    ).model_dump()
    assert _AGENT_BEARER not in agent.text


@pytest.mark.asyncio
async def test_managed_audit_distinguishes_colliding_targets_without_human_ownership(oauth: GoogleProvider) -> None:
    runtime = await prepared_inmemory_runtime()
    try:
        database = runtime.database
        credentials = create_agent_credential_service(database, AdministratorAccess("admins"), registry=DEFAULT_TARGET_REGISTRY)
        issued = await credentials.create(
            AdministratorPrincipal(memberships=("admins",)),
            CreateAgent(display_name="Audit", memberships=(), expires_at=NeverExpires.NEVER),
        )
        adapter = ServiceAdapter()
        target = await adapter.create(database, issued.metadata.agent_id, ())
        credential = ManagedCredential(target, adapter.credential_id, "umbod:mcp")
        verify = AsyncMock(return_value=credential)
        binding = BearerBinding("service", lambda raw: raw == "service-token", Mock(return_value=verify), False)
        identities = IdentityRegistrations((*DEFAULT_IDENTITIES.entries, IdentityRegistration(adapter.registration(), binding)))
        auth = create_public_managed_auth(oauth, database, identities)
        for bearer, kind, legacy_id in (
            (issued.token.get_secret_value(), "agent", target.target_id),
            ("service-token", adapter.kind, None),
        ):
            _assert_managed_audit(
                auth, bearer, kind, target.target_id, legacy_id, (issued.metadata.credential_id, credential.credential_id),
            )
        oauth.verify_token.assert_not_awaited()
    finally:
        await runtime.shutdown()


def _assert_managed_audit(
    auth: AuthProvider, bearer: str, kind: str, target_id: str, agent_id: str | None, credential_ids: tuple[str, ...],
) -> None:
    server = FastMCP("agent-audit-test", auth=auth)
    actors: list[McpInvocationActor] = []
    events: list[McpAuditEvent] = []

    @server.tool(name="get_caller")
    def caller(context: Context) -> None:
        source = McpAuditIdentityAdapter()
        actor = source.invocation_actor(context)
        actors.append(actor)
        for identity in (source.identity_from_request(context), audit_identity_from_invocation_actor(actor)):
            events.append(McpAuditEvent(
                McpAuditActivityType.TOOL_INVOCATION, identity.actor, identity.client,
                McpServerAuditTarget("test"), McpAuditSuccess(), 1, McpAuditCorrelation("trace"),
            ))

    with TestClient(server.http_app(stateless_http=True, json_response=True)) as client:
        response = client.post("/mcp", headers={**_ACCEPT, "Authorization": f"Bearer {bearer}"}, json=_CALL)

    assert response.status_code == 200
    actor, = actors
    assert actor.authenticated_user_id is None
    assert actor.agent_client_id == agent_id
    assert isinstance(actor.usage_owner, UnavailableUsageOwner)
    assert len(events) == 2
    for event in events:
        record = StructuredMcpAuditFormatter().format_mcp_activity(event)
        assert record.attributes["mcp.actor.target_kind"] == kind
        assert record.attributes["mcp.actor.target_id"] == target_id
        assert record.attributes.get("mcp.client.id") == agent_id
        assert "enduser.id" not in record.attributes
        for secret in (bearer, *credential_ids):
            assert secret not in repr((actor, event, record))


@pytest.mark.parametrize(("bearer", "groups"), [(_HUMAN_BEARER, ["administrators"]), (_AGENT_BEARER, [])])
def test_mcp_administrator_principal_reads_membership_only_for_human_tokens(
    oauth: GoogleProvider, verifier: AsyncMock, bearer: str, groups: list[str],
) -> None:
    server = FastMCP("administrator-principal-test", auth=_auth(oauth, verifier))

    @server.tool(name="get_caller")
    def caller() -> dict[str, tuple[str, ...]]:
        return {"groups": current_administrator_principal("groups").memberships}

    with TestClient(server.http_app(stateless_http=True, json_response=True)) as client:
        response = client.post("/mcp", headers={**_ACCEPT, "Authorization": f"Bearer {bearer}"}, json=_CALL)

    assert response.status_code == 200
    assert response.json()["result"]["structuredContent"] == {"groups": groups}
