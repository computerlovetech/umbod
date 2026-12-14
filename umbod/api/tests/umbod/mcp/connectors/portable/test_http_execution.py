from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, create_autospec
from uuid import uuid4

import pytest
from pydantic import SecretStr
from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, HttpRequestBoundary, HttpTransport, RawHttpResponse

from umbod.core.connectors.http_authorization import NoTrustedAuthorization, TrustedAuthorization, TrustedHeaderAuthorization
from umbod.core.connectors.portable.drafts import DraftReceipt
from umbod.core.connectors.portable.managed.http_authentication import (
    PortableHttpAuthenticationKey, PortableHttpAuthenticationMetadata, PortableHttpAuthenticationSnapshot,
    PortableHttpAuthorizationUnavailable, VersionedPortableHttpAuthentication,
)
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.models import ManagedHttpTargetDeclaration
from umbod.core.connectors.portable.managed.pinned_source import EffectivePortablePin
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
    transport = http_execution.AdmittedPortableHttpsTransport(connector_id, snapshot, store, AsyncMock())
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
