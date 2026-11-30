from collections.abc import Callable
from contextlib import aclosing
from urllib.parse import urlsplit

import httpx2
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    build_protected_resource_metadata_discovery_urls,
    extract_resource_metadata_from_www_auth,
    handle_auth_metadata_response,
    handle_protected_resource_response,
    validate_metadata_issuer,
)
from mcp.shared.auth import OAuthMetadata, ProtectedResourceMetadata
from mcp.shared.auth_utils import check_resource_allowed, resource_url_from_server_url
from pydantic import TypeAdapter

from umbod.core.connectors.downstream_mcp.models import EndpointUrl
from umbod.core.connectors.downstream_mcp.oauth.ports import OAuthDiscoveryPreview
from umbod.core.connectors.downstream_mcp.oauth.provider import registration_mode
from umbod.core.network.http import (
    AsyncHttpClient,
    ClientHttpTimeout,
    HttpRedirectPolicy,
    HttpRequest,
    NoHttpBody,
)

_MAXIMUM_METADATA_BYTES = 1024 * 1024


class HttpOAuthDiscovery:
    def __init__(self, clients: Callable[[], AsyncHttpClient]) -> None:
        self._clients = clients

    async def discover(self, endpoint: str) -> OAuthDiscoveryPreview:
        async with aclosing(self._clients()) as client:
            challenge = await _get(client, endpoint)
            hint = extract_resource_metadata_from_www_auth(challenge)
            resource_addresses = build_protected_resource_metadata_discovery_urls(
                hint, endpoint
            )
            resource = await _discover_resource(client, resource_addresses)
            suggested = _public_https(str(resource.resource)) if resource else endpoint
            issuer = str(resource.authorization_servers[0]) if resource else None
            authorization_addresses = (
                build_oauth_authorization_server_metadata_discovery_urls(
                    issuer, endpoint
                )
            )
            parsed = urlsplit(endpoint)
            expected_issuer = issuer or f"{parsed.scheme}://{parsed.netloc}"
            metadata = await _discover_authorization_server(
                client, authorization_addresses, expected_issuer
            )

            return OAuthDiscoveryPreview(
                canonical_endpoint=suggested,
                endpoint_differs=not check_resource_allowed(
                    requested_resource=resource_url_from_server_url(endpoint),
                    configured_resource=suggested,
                ),
                issuer=str(metadata.issuer) if metadata else "",
                available_scopes=(resource.scopes_supported if resource else None)
                or (metadata.scopes_supported if metadata else None)
                or [],
                registration=registration_mode(metadata) if metadata else "unknown",
            )


async def _discover_resource(
    client: AsyncHttpClient, addresses: list[str]
) -> ProtectedResourceMetadata | None:
    for address in addresses:
        resource = await handle_protected_resource_response(await _get(client, address))
        if resource:
            return resource
    return None


async def _discover_authorization_server(
    client: AsyncHttpClient, addresses: list[str], issuer: str
) -> OAuthMetadata | None:
    for address in addresses:
        should_continue, metadata = await handle_auth_metadata_response(
            await _get(client, address)
        )
        if metadata:
            validate_metadata_issuer(metadata, issuer)
            for advertised_endpoint in (
                metadata.authorization_endpoint,
                metadata.token_endpoint,
                metadata.registration_endpoint,
            ):
                if advertised_endpoint:
                    _public_https(str(advertised_endpoint))
            return metadata
        if not should_continue:
            break
    return None


def _public_https(value: str) -> str:
    url = str(TypeAdapter(EndpointUrl).validate_python(value))
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.query or parsed.fragment:
        raise ValueError("Metadata URLs must use HTTPS without query or fragment")
    return url


async def _get(client: AsyncHttpClient, address: str) -> httpx2.Response:
    request = HttpRequest(
        method="GET",
        url=_public_https(address),
        headers={},
        query={},
        body=NoHttpBody(),
        timeout=ClientHttpTimeout.DEFAULT,
        redirects=HttpRedirectPolicy.DENY,
    )
    async with client.stream(request) as response:
        content = bytearray()
        async for chunk in response.aiter_bytes():
            if len(content) + len(chunk) > _MAXIMUM_METADATA_BYTES:
                raise ValueError("Metadata response too large")
            content.extend(chunk)
        return httpx2.Response(
            response.status_code,
            headers={
                name: value
                for name, value in response.headers.items()
                if name.lower() not in {"content-encoding", "content-length"}
            },
            content=bytes(content),
        )
