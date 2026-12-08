import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
from mcp.client.auth import OAuthFlowError
from pydantic import JsonValue

from umbod.core.connectors.downstream_mcp.oauth.ports import OAuthDiscovery
from umbod.core.network.http import (
    AsyncHttpStreamResponse,
    ClientHttpTimeout,
    HttpRedirectPolicy,
    HttpRequest,
    NoHttpBody,
)
from umbod.infrastructure.mcp_oauth import HttpOAuthDiscovery

_ENDPOINT = "https://tools.example/mcp"
_RESOURCE_METADATA = "https://tools.example/.well-known/oauth-protected-resource"
_AUTH_METADATA = "https://tools.example/.well-known/oauth-authorization-server"

pytestmark = pytest.mark.asyncio


@dataclass(frozen=True)
class MetadataResponse:
    status_code: int
    headers: Mapping[str, str]
    chunks: tuple[bytes, ...]

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            yield chunk


class MetadataClient:
    def __init__(self, responses: Mapping[str, MetadataResponse]) -> None:
        self.responses = responses
        self.requested: list[str] = []
        self.released: list[str] = []
        self.closed = False

    @asynccontextmanager
    async def stream(
        self, request: HttpRequest
    ) -> AsyncIterator[AsyncHttpStreamResponse]:
        assert request.method == "GET"
        assert request.headers == {}
        assert request.query == {}
        assert isinstance(request.body, NoHttpBody)
        assert request.timeout is ClientHttpTimeout.DEFAULT
        assert request.redirects is HttpRedirectPolicy.DENY
        assert not self.closed
        assert self.requested == self.released

        self.requested.append(request.url)
        try:
            yield self.responses.get(request.url, MetadataResponse(404, {}, ()))
        finally:
            self.released.append(request.url)

    async def aclose(self) -> None:
        assert self.requested == self.released
        self.closed = True

    def discovery(self) -> OAuthDiscovery:
        return HttpOAuthDiscovery(lambda: self)


def _json_response(metadata: dict[str, JsonValue]) -> MetadataResponse:
    return MetadataResponse(200, {}, (json.dumps(metadata).encode(),))


def _authorization_metadata(
    issuer: str, extra: dict[str, JsonValue]
) -> MetadataResponse:
    return _json_response(
        {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "response_types_supported": ["code"],
            **extra,
        }
    )


async def test_discovery_follows_metadata_hint_and_prefers_resource_scopes() -> None:
    hint = "https://tools.example/metadata"
    issuer = "https://auth.example"
    client = MetadataClient(
        {
            _ENDPOINT: MetadataResponse(
                401, {"WWW-Authenticate": f'Bearer resource_metadata="{hint}"'}, ()
            ),
            hint: _json_response(
                {
                    "resource": "https://canonical.example/mcp",
                    "authorization_servers": [issuer],
                    "scopes_supported": ["read", "write"],
                }
            ),
            f"{issuer}/.well-known/oauth-authorization-server": _authorization_metadata(
                issuer,
                {
                    "scopes_supported": ["fallback"],
                    "client_id_metadata_document_supported": True,
                },
            ),
        }
    )

    result = await client.discovery().discover(_ENDPOINT)

    assert result.model_dump() == {
        "canonical_endpoint": "https://canonical.example/mcp",
        "endpoint_differs": True,
        "issuer": issuer,
        "available_scopes": ["read", "write"],
        "registration": "hosted_metadata",
    }
    assert client.requested == [
        _ENDPOINT,
        hint,
        f"{issuer}/.well-known/oauth-authorization-server",
    ]
    assert client.closed


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://example.com/mcp", "development HTTP endpoint must be loopback"),
        ("https://user:secret@example.com/mcp", "endpoint URL must not contain user-info"),
        ("https://example.com/mcp?token=secret", "Metadata URLs must use HTTPS without query or fragment"),
        ("https://example.com/mcp#fragment", "endpoint URL must not contain a fragment"),
    ],
)
async def test_discovery_rejects_unsafe_endpoints_before_requesting(url: str, message: str) -> None:
    client = MetadataClient({})

    with pytest.raises(ValueError, match=message):
        await client.discovery().discover(url)

    assert client.requested == []
    assert client.closed


async def test_discovery_rejects_insecure_metadata_hint_before_requesting_it() -> None:
    client = MetadataClient(
        {
            _ENDPOINT: MetadataResponse(
                401,
                {
                    "WWW-Authenticate": 'Bearer resource_metadata="http://tools.example/metadata"'
                },
                (),
            )
        }
    )

    with pytest.raises(ValueError, match="HTTPS"):
        await client.discovery().discover(_ENDPOINT)

    assert client.requested == [_ENDPOINT]


async def test_discovery_rejects_wrong_issuer() -> None:
    client = MetadataClient(
        {_AUTH_METADATA: _authorization_metadata("https://wrong.example", {})}
    )

    with pytest.raises(OAuthFlowError, match="issuer mismatch"):
        await client.discovery().discover(_ENDPOINT)


async def test_discovery_falls_back_to_root_resource_metadata_and_oidc_scopes() -> None:
    issuer = "https://tools.example"
    oidc_metadata = f"{issuer}/.well-known/openid-configuration"
    client = MetadataClient(
        {
            f"{_RESOURCE_METADATA}/mcp": MetadataResponse(200, {}, (b"invalid",)),
            _RESOURCE_METADATA: _json_response(
                {"resource": issuer, "authorization_servers": [issuer]}
            ),
            oidc_metadata: _authorization_metadata(
                issuer, {"scopes_supported": ["read"]}
            ),
        }
    )

    result = await client.discovery().discover(_ENDPOINT)

    assert not result.endpoint_differs
    assert result.available_scopes == ["read"]
    assert client.requested == [
        _ENDPOINT,
        f"{_RESOURCE_METADATA}/mcp",
        _RESOURCE_METADATA,
        _AUTH_METADATA,
        oidc_metadata,
    ]


async def test_discovery_rejects_insecure_token_endpoint() -> None:
    client = MetadataClient(
        {
            _AUTH_METADATA: _authorization_metadata(
                "https://tools.example",
                {"token_endpoint": "http://tools.example/token"},
            )
        }
    )

    with pytest.raises(ValueError, match="HTTPS"):
        await client.discovery().discover(_ENDPOINT)


async def test_discovery_closes_stream_and_client_on_oversize_body() -> None:
    client = MetadataClient(
        {_ENDPOINT: MetadataResponse(401, {}, (b"a" * (1024 * 1024), b"a"))}
    )

    with pytest.raises(ValueError, match="Metadata response too large"):
        await client.discovery().discover(_ENDPOINT)

    assert client.requested == client.released == [_ENDPOINT]
    assert client.closed
