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


@pytest.mark.asyncio
async def test_only_mapped_operations_resolve_admin_token_at_send_time(monkeypatch: pytest.MonkeyPatch) -> None:
    connector_id, revision_id, version = uuid4(), uuid4(), uuid4()
    snapshot = PortableHttpAuthenticationSnapshot(
        EffectivePortablePin(DraftReceipt(uuid4(), revision_id, "a" * 64), "profile"),
        (ManagedHttpTargetDeclaration(target_id="api", description="Items", token_header="X-API-Key"),),
        {"api": VersionedPortableHttpAuthentication(
            PortableHttpAuthenticationMetadata(origin="https://items.example", authentication_type="header_token"),
            version, True,
        )},
    )
    store = create_autospec(DatabasePortableHttpAuthenticationStore, instance=True)
    store.header_token_for.return_value = SecretStr("admin-token")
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
    boundary = HttpRequestBoundary(targets={"api": "Items"}, transport=transport, operations={
        "public": {"target": "api", "method": "GET", "path": ["public"]},
        "private": {"target": "api", "method": "GET", "path": ["private"], "headers": {"X-API-Key": {"source": "token"}}},
    })
    assert (await boundary.dispatch({"operation": "public", "path": {}, "query": {}}))["status"] == 204
    store.header_token_for.assert_not_awaited()
    private = {"operation": "private", "path": {}, "query": {}}
    assert (await boundary.dispatch(private))["status"] == 204
    store.header_token_for.assert_awaited_once_with(PortableHttpAuthenticationKey(connector_id, revision_id, "api"), version, "X-API-Key")
    assert observed == [NoTrustedAuthorization(), TrustedHeaderAuthorization(header_name="X-API-Key", token=SecretStr("admin-token"))]
    store.header_token_for.side_effect = PortableHttpAuthorizationUnavailable()
    assert await boundary.dispatch(private) == {"error": "policy_denied"}
    with pytest.raises(HttpPolicyDenied):
        await transport.send(HttpRequest("api", "GET", (), (), "status", token_header="X-Other"))
    assert len(observed) == 2
