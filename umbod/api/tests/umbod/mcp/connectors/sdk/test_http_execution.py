import asyncio
from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, create_autospec
from uuid import UUID, uuid4

import anyio
import pytest
from pydantic import SecretStr
from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, HttpRequestBoundary, HttpTransport, RawHttpResponse

from tests.support.sdk_https import ControlledNetwork
from umbod.core.connectors.http_authorization import NoTrustedAuthorization, TrustedAuthorization, TrustedBearerAuthorization, TrustedHeaderAuthorization
from umbod.core.connectors.sdk.drafts import DraftReceipt
from umbod.core.connectors.sdk.managed.http_authentication import (
    OAuth2SdkHttp, SdkHttpAuthenticationKey, SdkHttpAuthenticationMetadata, SdkHttpAuthenticationSnapshot,
    SdkHttpAuthorizationUnavailable, VersionedSdkHttpAuthentication,
)
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.managed.http_inventory import ManagedHttpTargetDeclaration
from umbod.core.connectors.sdk.managed.pinned_source import EffectiveSdkPin
from umbod.core.connectors.sdk.oauth import OAuthTokenProvider, OAuthTokenUnavailable
from umbod.infrastructure import SdkHttpBindingFactory, create_bound_sdk_https_transport, oauth_token_provider


@pytest.mark.parametrize("slots", [("default",), ("secret",), ("default", "secret")])
@pytest.mark.asyncio
async def test_only_mapped_operations_resolve_admin_tokens_at_send_time(
    slots: tuple[str, ...],
) -> None:
    connector_id, revision_id, version = uuid4(), uuid4(), uuid4()
    snapshot = SdkHttpAuthenticationSnapshot(
        EffectiveSdkPin(DraftReceipt(uuid4(), revision_id, "a" * 64), "profile"),
        (ManagedHttpTargetDeclaration(target_id="api", description="Items", token_headers={"default": "X-API-Key", "secret": "X-API-Secret"}),),
        {"api": VersionedSdkHttpAuthentication(
            SdkHttpAuthenticationMetadata(origin="https://items.example", authentication_type="header_token"),
            version, True,
        )},
    )
    store = create_autospec(DatabaseSdkHttpAuthenticationStore, instance=True)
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

    factory = SdkHttpBindingFactory(store, AsyncMock(), connect)
    binding = factory(connector_id, snapshot, AsyncMock())
    assert binding.origins == {"api": "https://items.example"}
    transport = binding.transport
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
        SdkHttpAuthenticationKey(connector_id, revision_id, "api"), version, snapshot.targets[0].token_headers,
    )
    expected = {declared[slot]: store.header_tokens_for.return_value[slot] for slot in slots}
    assert observed == [NoTrustedAuthorization(), TrustedHeaderAuthorization(tokens=expected)]
    store.header_tokens_for.side_effect = SdkHttpAuthorizationUnavailable()
    assert await boundary.dispatch(private) == {"error": "policy_denied"}
    with pytest.raises(HttpPolicyDenied):
        await transport.send(HttpRequest("api", "GET", (), (), "status", token_headers=(("secret", "X-API-Key"),)))
    assert len(observed) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "revoked", "unavailable"])
async def test_oauth_is_host_only_and_readmission_precedes_resource_send(
    outcome: str,
) -> None:
    connector_id, revision_id, version = uuid4(), uuid4(), uuid4()
    key = SdkHttpAuthenticationKey(connector_id, revision_id, "api")
    credentials = OAuth2SdkHttp(
        origin="https://items.example", authentication_type="oauth2", token_endpoint="https://login.example/token",
        client_id="private-client", client_secret=SecretStr("private-secret"), scopes=["items.read"],
    )
    snapshot = SdkHttpAuthenticationSnapshot(
        EffectiveSdkPin(DraftReceipt(uuid4(), revision_id, "a" * 64), "profile"),
        (ManagedHttpTargetDeclaration(target_id="api", description="Items", authentication="bearer"),),
        {"api": VersionedSdkHttpAuthentication(
            SdkHttpAuthenticationMetadata.model_validate(credentials, from_attributes=True), version, True,
        )},
    )
    store = create_autospec(DatabaseSdkHttpAuthenticationStore, instance=True)
    store.oauth2_for.return_value = credentials
    provider = create_autospec(OAuthTokenProvider, instance=True)
    token_issued = False

    async def issue_token(*args: object, **kwargs: object) -> SecretStr:
        nonlocal token_issued
        if outcome == "unavailable":
            raise OAuthTokenUnavailable()
        token_issued = True
        return SecretStr("host-token")

    async def revalidate() -> None:
        if outcome == "revoked" and token_issued:
            raise HttpPolicyDenied("Revoked")

    provider.access_token.side_effect = issue_token
    sent: list[TrustedAuthorization] = []

    def connect(target: str, host: str, authorize: Callable[[], Awaitable[TrustedAuthorization]]) -> HttpTransport:
        class Upstream:
            async def send(self, request: HttpRequest) -> RawHttpResponse:
                assert target == request.target and host == "items.example" and not request.headers
                sent.append(await authorize())
                return RawHttpResponse(204, b"")

        return Upstream()

    factory = SdkHttpBindingFactory(store, provider, connect)
    transport = factory(connector_id, snapshot, revalidate).transport
    boundary = HttpRequestBoundary(targets={"api": "Items"}, transport=transport, operations={
        "write": {"target": "api", "method": "POST", "path": ["write"]},
    })
    result = await boundary.dispatch({"operation": "write", "path": {}, "query": {}})
    store.oauth2_for.assert_awaited_once_with(key, version)
    provider.access_token.assert_awaited_once_with(key, version, credentials, revalidate)
    store.bearer_token_for.assert_not_awaited()
    assert token_issued == (outcome != "unavailable")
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
    credentials = OAuth2SdkHttp(
        origin="https://items.example", authentication_type="oauth2", token_endpoint="https://login.example/token",
        client_id="private-client", client_secret=SecretStr("private-secret"), scopes=["items.write"],
    )
    store = create_autospec(DatabaseSdkHttpAuthenticationStore, instance=True)

    provider = oauth_token_provider()
    access_token = provider.access_token
    exchange_complete = False
    credentials_resolved = False
    admissions: set[str] = set()

    async def observe_exchange(
        key: SdkHttpAuthenticationKey, version: UUID, credentials: OAuth2SdkHttp, authorize: Callable[[], Awaitable[None]],
    ) -> SecretStr:
        nonlocal exchange_complete
        token = await access_token(key, version, credentials, authorize)
        exchange_complete = True
        return token

    monkeypatch.setattr(provider, "access_token", observe_exchange)

    async def revalidate() -> None:
        match network.writers:
            case [] if not network.lookups:
                admissions.add("before resource DNS")
            case [resource] if not credentials_resolved and not resource.writes:
                admissions.add("before credential resolution")
            case [resource, issuer] if not resource.writes and not issuer.writes:
                admissions.add("before token write")
            case [resource, issuer] if issuer.writes and exchange_complete and not resource.writes:
                admissions.add("after exchange before resource write")

    async def resolve(key: SdkHttpAuthenticationKey, version: UUID) -> OAuth2SdkHttp:
        nonlocal credentials_resolved
        credentials_resolved = True
        network.response = (
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n"
            b'{"access_token":"issued-token","token_type":"Bearer","expires_in":300}'
        )
        return credentials

    store.oauth2_for.side_effect = resolve
    snapshot = SdkHttpAuthenticationSnapshot(
        EffectiveSdkPin(DraftReceipt(uuid4(), uuid4(), "a" * 64), "profile"),
        (ManagedHttpTargetDeclaration(target_id="api", description="Items", authentication="oauth2", scopes=["items.write"]),),
        {"api": VersionedSdkHttpAuthentication(
            SdkHttpAuthenticationMetadata.model_validate(credentials, from_attributes=True), uuid4(), True,
        )},
    )
    factory = SdkHttpBindingFactory(store, provider, create_bound_sdk_https_transport)
    transport = factory(uuid4(), snapshot, revalidate).transport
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
    assert admissions >= {
        "before resource DNS", "before credential resolution", "before token write", "after exchange before resource write",
    }
    network.response = b"HTTP/1.1 204 No Content\r\n\r\n"
    second = await boundary.dispatch({"operation": "write", "path": {}, "query": {}})
    assert second["status"] == 204
    assert [attempt.hostname for attempt in network.attempts[2:]] == ["items.example", "login.example"]
