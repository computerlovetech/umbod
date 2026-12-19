import asyncio
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, create_autospec
from uuid import UUID, uuid4

import anyio
import pytest
from pydantic import SecretStr
from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, HttpRequestBoundary, HttpTransport, RawHttpResponse

from tests.support.portable_https import ControlledNetwork
from umbod.core.connectors.http_authorization import NoTrustedAuthorization, TrustedAuthorization, TrustedBearerAuthorization, TrustedHeaderAuthorization
from umbod.core.connectors.portable.drafts import DraftReceipt
from umbod.core.connectors.portable.managed.http_authentication import (
    OAuth2PortableHttp, PortableHttpAuthenticationKey, PortableHttpAuthenticationMetadata, PortableHttpAuthenticationSnapshot,
    PortableHttpAuthorizationUnavailable, VersionedPortableHttpAuthentication,
)
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.pinned_source import EffectivePortablePin
from umbod.core.connectors.portable.oauth import OAuthTokenProvider, OAuthTokenUnavailable
from umbod.infrastructure import oauth_token_provider
from umbod.mcp.connectors.portable import http_execution


@pytest.mark.parametrize("slots", [("default",), ("secret",), ("default", "secret")])
@pytest.mark.asyncio
async def test_only_mapped_operations_resolve_admin_tokens_at_send_time(
    monkeypatch: pytest.MonkeyPatch, slots: tuple[str, ...],
) -> None:
    connector_id, revision_id, version = uuid4(), uuid4(), uuid4()
    snapshot = PortableHttpAuthenticationSnapshot(
        EffectivePortablePin(DraftReceipt(uuid4(), revision_id, "a" * 64), "profile"),
        (ManagedHttpTargetDeclaration(target_id="api", description="Items", token_headers={"default": "X-API-Key", "secret": "X-API-Secret"}),),
        {"api": VersionedPortableHttpAuthentication(
            PortableHttpAuthenticationMetadata(origin="https://items.example", authentication_type="header_token"),
            version, True,
        )},
    )
    store = create_autospec(DatabasePortableHttpAuthenticationStore, instance=True)
    store.header_tokens_for.return_value = {"default": SecretStr("admin-token"), "secret": SecretStr("extra-token")}
    observed: list[TrustedAuthorization] = []

    def connect(target: str, host: str, authorize: Callable[[], Awaitable[TrustedAuthorization]]) -> HttpTransport:
        class Upstream:
            async def send(self, request: HttpRequest) -> RawHttpResponse:
                assert target == request.target and host == "items.example"
                assert not request.headers
                observed.append(await authorize())
                return RawHttpResponse(204, b"")

        return Upstream()

    monkeypatch.setattr(http_execution, "create_bound_portable_https_transport", connect)
    transport = http_execution.AdmittedPortableHttpsTransport(connector_id, snapshot, store, AsyncMock(), AsyncMock())
    declared = snapshot.targets[0].token_headers
    boundary = HttpRequestBoundary(targets={"api": "Items"}, transport=transport, operations={
        "public": {"target": "api", "method": "GET", "path": ["public"]},
        "private": {"target": "api", "method": "POST", "path": ["private"], "headers": {
            declared[slot]: {"source": "token", "slot": slot} for slot in slots
        }},
    })
    assert (await boundary.dispatch({"operation": "public", "path": {}, "query": {}}))["status"] == 204
    store.header_tokens_for.assert_not_awaited()
    private = {"operation": "private", "path": {}, "query": {}}
    assert (await boundary.dispatch(private))["status"] == 204
    store.header_tokens_for.assert_awaited_once_with(
        PortableHttpAuthenticationKey(connector_id, revision_id, "api"), version, snapshot.targets[0].token_headers,
    )
    expected = {declared[slot]: store.header_tokens_for.return_value[slot] for slot in slots}
    assert observed == [NoTrustedAuthorization(), TrustedHeaderAuthorization(tokens=expected)]
    store.header_tokens_for.side_effect = PortableHttpAuthorizationUnavailable()
    assert await boundary.dispatch(private) == {"error": "policy_denied"}
    with pytest.raises(HttpPolicyDenied):
        await transport.send(HttpRequest("api", "GET", (), (), "status", token_headers=(("secret", "X-API-Key"),)))
    assert len(observed) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "revoked", "unavailable"])
async def test_oauth_is_host_only_and_readmission_precedes_resource_send(
    monkeypatch: pytest.MonkeyPatch, outcome: str,
) -> None:
    connector_id, revision_id, version = uuid4(), uuid4(), uuid4()
    key = PortableHttpAuthenticationKey(connector_id, revision_id, "api")
    credentials = OAuth2PortableHttp(
        origin="https://items.example", authentication_type="oauth2", token_endpoint="https://login.example/token",
        client_id="private-client", client_secret=SecretStr("private-secret"), scopes=["items.read"],
    )
    snapshot = PortableHttpAuthenticationSnapshot(
        EffectivePortablePin(DraftReceipt(uuid4(), revision_id, "a" * 64), "profile"),
        (ManagedHttpTargetDeclaration(target_id="api", description="Items", authentication="bearer"),),
        {"api": VersionedPortableHttpAuthentication(
            PortableHttpAuthenticationMetadata.model_validate(credentials, from_attributes=True), version, True,
        )},
    )
    store = create_autospec(DatabasePortableHttpAuthenticationStore, instance=True)
    store.oauth2_for.return_value = credentials
    provider = create_autospec(OAuthTokenProvider, instance=True)
    provider.access_token.return_value = SecretStr("host-token")
    revalidate = AsyncMock()
    if outcome == "revoked":
        revalidate.side_effect = [None, HttpPolicyDenied("Revoked")]
    if outcome == "unavailable":
        provider.access_token.side_effect = OAuthTokenUnavailable()
    sent: list[TrustedAuthorization] = []

    def connect(target: str, host: str, authorize: Callable[[], Awaitable[TrustedAuthorization]]) -> HttpTransport:
        class Upstream:
            async def send(self, request: HttpRequest) -> RawHttpResponse:
                assert target == request.target and host == "items.example" and not request.headers
                sent.append(await authorize())
                return RawHttpResponse(204, b"")

        return Upstream()

    monkeypatch.setattr(http_execution, "create_bound_portable_https_transport", connect)
    transport = http_execution.AdmittedPortableHttpsTransport(connector_id, snapshot, store, revalidate, provider)
    boundary = HttpRequestBoundary(targets={"api": "Items"}, transport=transport, operations={
        "write": {"target": "api", "method": "POST", "path": ["write"]},
    })
    result = await boundary.dispatch({"operation": "write", "path": {}, "query": {}})
    store.oauth2_for.assert_awaited_once_with(key, version)
    provider.access_token.assert_awaited_once_with(key, version, credentials, revalidate)
    store.bearer_token_for.assert_not_awaited()
    if outcome == "success":
        authorization, = sent
        assert isinstance(authorization, TrustedBearerAuthorization) and authorization.token == SecretStr("host-token")
        assert authorization.protected_values == (SecretStr(credentials.client_id), credentials.client_secret)
        assert result["status"] == 204 and "host-token" not in repr(result)
    else:
        assert not sent and result == {"error": "policy_denied"}


@pytest.mark.asyncio
async def test_client_credentials_and_api_token_go_to_separate_hosts_without_replaying_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = ControlledNetwork()
    network.response = b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n"
    monkeypatch.setattr(anyio, "getaddrinfo", network.resolve)
    monkeypatch.setattr(asyncio, "open_connection", network.connect)
    credentials = OAuth2PortableHttp(
        origin="https://items.example", authentication_type="oauth2", token_endpoint="https://login.example/token",
        client_id="private-client", client_secret=SecretStr("private-secret"), scopes=["items.write"],
    )
    store = create_autospec(DatabasePortableHttpAuthenticationStore, instance=True)

    async def resolve(key: PortableHttpAuthenticationKey, version: UUID) -> OAuth2PortableHttp:
        network.response = (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n"
            b'{"access_token":"issued-token","token_type":"Bearer","expires_in":300}'
        )
        return credentials

    store.oauth2_for.side_effect = resolve
    snapshot = PortableHttpAuthenticationSnapshot(
        EffectivePortablePin(DraftReceipt(uuid4(), uuid4(), "a" * 64), "profile"),
        (ManagedHttpTargetDeclaration(target_id="api", description="Items", authentication="oauth2", scopes=["items.write"]),),
        {"api": VersionedPortableHttpAuthentication(
            PortableHttpAuthenticationMetadata.model_validate(credentials, from_attributes=True), uuid4(), True,
        )},
    )
    revalidate = AsyncMock()
    transport = http_execution.AdmittedPortableHttpsTransport(uuid4(), snapshot, store, revalidate, oauth_token_provider())
    boundary = HttpRequestBoundary(targets={"api": "Items"}, transport=transport, operations={
        "write": {"target": "api", "method": "POST", "path": ["write"]},
    })
    result = await boundary.dispatch({"operation": "write", "path": {}, "query": {}})
    assert result["status"] == 401 and "issued-token" not in repr(result)
    assert [attempt.hostname for attempt in network.attempts] == ["items.example", "login.example"]
    resource, issuer = network.writers
    write, = resource.writes
    exchange, = issuer.writes
    assert b"POST /write " in write and b"Authorization: Bearer issued-token\r\n" in write
    assert b"POST /token " in exchange and b"Authorization: Basic " in exchange
    assert b"Basic " not in write and b"issued-token" not in exchange
    assert revalidate.await_count == 3
    network.response = b"HTTP/1.1 204 No Content\r\n\r\n"
    second = await boundary.dispatch({"operation": "write", "path": {}, "query": {}})
    assert second["status"] == 204
    assert [attempt.hostname for attempt in network.attempts[2:]] == ["items.example", "login.example"]
