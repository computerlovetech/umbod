from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import timedelta
from functools import partial
from pathlib import Path
from ssl import SSLContext
from typing import Any

import httpx2
import pytest
from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.http import create_streamable_http_app
from fastmcp_events import WebhookDelivery
from key_value.aio.protocols import AsyncKeyValue

from tests.umbod.mcp.test_http_transport import HEADERS
from umbod.config import AppConfig, OperatorSettings, build_app_config
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.persistence import PersistenceRuntime
from umbod.mcp.auth.factory import MCPAuthProviderFactory
from umbod.mcp.auth.transport import configured_mcp_transport_authentication
from umbod.mcp.events import PublicEvents
from umbod.mcp.http_transport import create_mcp_http_app
from umbod.mcp.public_app import build_mcp, build_mcp_with_events, configured_mcp_connector_adapters
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry


_VERSION = "2026-07-28"
INBOX = "messaging.inbox.message_received"
CHANNEL = "messaging.channel.message_received"
FEED = "messaging.feed.event_published"
GROUP = "internal"
CLAIM = "permission_groups"
ISSUER = "https://login.microsoftonline.com/tenant/v2.0"
DELIVERY_INTERVAL = 0.05


@pytest.fixture
def event_settings(tmp_path: Path) -> AppConfig:
    return build_app_config(OperatorSettings(
        _env_file=None, profile="production", auth="entra", root_secret="event-test-root-secret",
        oidc_client_id="mcp-client", oidc_client_secret="mcp-secret", oidc_tenant_id="tenant",
        oidc_required_scopes=["read"], oidc_issuer_url=ISSUER, oidc_audience="mcp-client",
        mcp_permission_claim=CLAIM, admin_membership_claim="roles", personal_connections_identity_namespace="example",
        personal_connections_oauth_enabled=False, data_dir=str(tmp_path),
    ))


class WireVerifier(TokenVerifier):
    async def verify_token(self, token: str) -> AccessToken:
        return AccessToken(token=token, client_id="mcp-client", scopes=["read"], claims={
            **({} if token == "no-issuer" else {"iss": "https://other.example" if token == "foreign" else ISSUER}),
            "sub": "member" if token == "foreign" else token,
            CLAIM: [GROUP] if token == "outsider" else ["external"],
        })


@asynccontextmanager
async def create_replica(settings: AppConfig, runtime: PersistenceRuntime) -> AsyncIterator[httpx2.AsyncClient]:
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=(CLAIM,))
    server = await build_mcp(settings, MCPAuthProviderFactory().create(settings), runtime, permissions)
    async with http_client(server, "member", WireVerifier()) as client:
        yield client


type WebhookReplica = Callable[[], AbstractAsyncContextManager[tuple[httpx2.AsyncClient, PublicEvents]]]


@asynccontextmanager
async def create_webhook_replica(
    settings: AppConfig, runtime: PersistenceRuntime, ssl_context: SSLContext, *,
    automatic: bool = False, verifier: TokenVerifier | None = None,
) -> AsyncIterator[tuple[httpx2.AsyncClient, PublicEvents]]:
    def delivery(store: AsyncKeyValue) -> WebhookDelivery:
        create = partial(
            WebhookDelivery, store=store, ssl_context=ssl_context, allow_private_addresses=True,
            min_ttl=timedelta(milliseconds=100), interval=DELIVERY_INTERVAL,
        )
        return create() if automatic else create(sender=False)

    ciphers, downstream_client_factory = await configured_mcp_connector_adapters(settings, runtime)
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=(CLAIM,))
    server, events = await build_mcp_with_events(
        settings, configured_mcp_transport_authentication(settings), runtime, permissions,
        telemetry=create_configured_mcp_telemetry(settings), downstream_client_factory=downstream_client_factory,
        ciphers=ciphers, delivery_factory=delivery,
    )
    async with http_client(server, "member", verifier or WireVerifier()) as client:
        yield client, events


@asynccontextmanager
async def http_client(
    server: FastMCP, bearer: str, verifier: TokenVerifier | None = None,
) -> AsyncIterator[httpx2.AsyncClient]:
    if verifier is None:
        app = create_mcp_http_app(server, path="/mcp", max_request_body_bytes=4096)
    else:
        app = create_streamable_http_app(server, "/mcp", auth=verifier, max_request_body_size=4096)
    async with (
        app.router.lifespan_context(app),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app), base_url="http://localhost",
            headers={**HEADERS, "authorization": f"Bearer {bearer}"},
        ) as client,
    ):
        yield client


type Replica = Callable[[], AbstractAsyncContextManager[httpx2.AsyncClient]]


async def request(
    client: httpx2.AsyncClient, method: str, params: dict[str, Any], **headers: str,
) -> httpx2.Response:
    meta = {"io.modelcontextprotocol/protocolVersion": _VERSION, "io.modelcontextprotocol/clientCapabilities": {}}
    return await client.post("/mcp", headers={
        "mcp-protocol-version": _VERSION, "mcp-method": method, **headers,
    }, json={"jsonrpc": "2.0", "id": 7, "method": method, "params": {"_meta": meta, **params}})


async def poll(
    client: httpx2.AsyncClient, name: str, arguments: dict[str, object], *, bearer: str = "", **params: object,
) -> dict[str, Any]:
    headers = {"mcp-name": name}
    if bearer:
        headers["authorization"] = f"Bearer {bearer}"
    response = await request(client, "events/poll", {
        "name": name, "arguments": arguments, **params,
    }, **headers)
    return response.json()
