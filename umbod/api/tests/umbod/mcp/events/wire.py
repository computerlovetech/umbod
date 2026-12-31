import json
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
from fastmcp_events import WebhookDelivery
from key_value.aio.protocols import AsyncKeyValue

from tests.umbod.mcp.test_http_transport import HEADERS, INITIALIZE, rpc_result
from umbod.config.identity_policy import application_identities
from umbod.config import AppConfig, OperatorSettings, build_app_config
from tests.support.filesystem.namespaces import namespace_access
from umbod.core.filesystem.namespaces import CreateSharedNamespace
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.persistence import PersistenceRuntime
from umbod.infrastructure import ServerCompatibility, create_filesystem_namespace_management
from umbod.logging import create_application_failure_signal
from umbod.mcp.auth.factory import MCPAuthProviderFactory
from umbod.mcp.auth.transport import configured_mcp_transport_authentication
from umbod.mcp.events import PublicEvents
from umbod.mcp.http_transport import create_mcp_http_app
from umbod.mcp.logging.protocol import create_protocol_signal
from umbod.mcp.public_app import (
    build_mcp, build_mcp_with_events, configured_mcp_connector_adapters, public_events_compatibility,
)
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry


MODERN = "2026-07-28"
VERSIONS = ("2025-03-26", "2025-11-25", MODERN)
INBOX = "messaging.inbox.message_received"
CHANNEL = "messaging.channel.message_received"
FEED = "messaging.feed.event_published"
GROUP = "internal"
CLAIM = "permission_groups"
ISSUER = "https://login.microsoftonline.com/tenant/v2.0"
DELIVERY_INTERVAL = 0.05


async def shared_directory(persistence: PersistenceRuntime) -> str:
    management = create_filesystem_namespace_management(database=persistence.database, issuer=ISSUER)
    namespace = await management.create(CreateSharedNamespace(
        name="Shared", access_changes=[await namespace_access(persistence.database, GROUP, "read_write")],
    ))
    return str(namespace.root_node_id)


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


async def build_webhook_server(
    settings: AppConfig, runtime: PersistenceRuntime, ssl_context: SSLContext, *,
    automatic: bool = False, compatibility: ServerCompatibility | None = None,
) -> tuple[FastMCP, PublicEvents]:
    def delivery(store: AsyncKeyValue) -> WebhookDelivery:
        create = partial(
            WebhookDelivery, store=store, ssl_context=ssl_context, allow_private_addresses=True,
            min_ttl=timedelta(milliseconds=100), interval=DELIVERY_INTERVAL,
        )
        return create() if automatic else create(sender=False)

    ciphers, downstream_client_factory = await configured_mcp_connector_adapters(settings, runtime)
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=(CLAIM,))
    return await build_mcp_with_events(
        settings, configured_mcp_transport_authentication(settings), runtime, permissions,
        telemetry=create_configured_mcp_telemetry(settings), downstream_client_factory=downstream_client_factory,
        ciphers=ciphers, delivery_factory=delivery, registry=application_identities(settings).registry,
        compatibility=public_events_compatibility() if compatibility is None else compatibility,
    )


@asynccontextmanager
async def create_webhook_replica(
    settings: AppConfig, runtime: PersistenceRuntime, ssl_context: SSLContext, *,
    automatic: bool = False, verifier: TokenVerifier | None = None, compatibility: ServerCompatibility | None = None,
) -> AsyncIterator[tuple[httpx2.AsyncClient, PublicEvents]]:
    server, events = await build_webhook_server(
        settings, runtime, ssl_context, automatic=automatic, compatibility=compatibility,
    )
    async with http_client(server, "member", verifier or WireVerifier()) as client:
        yield client, events


@asynccontextmanager
async def http_client(
    server: FastMCP, bearer: str, verifier: TokenVerifier | None = None,
) -> AsyncIterator[httpx2.AsyncClient]:
    provider = server.auth
    try:
        server.auth = verifier or provider
        app = create_mcp_http_app(
            server, path="/mcp", max_request_body_bytes=4096,
            protocol_observations=create_protocol_signal(create_application_failure_signal()),
        )
    finally:
        server.auth = provider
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
    client: httpx2.AsyncClient, method: str, params: dict[str, Any], *, path: str = "/mcp", **headers: str,
) -> httpx2.Response:
    meta = {"io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {}}
    return await client.post(path, headers={
        "mcp-protocol-version": MODERN, "mcp-method": method, **headers,
    }, json={"jsonrpc": "2.0", "id": 7, "method": method, "params": {"_meta": meta, **params}})


def _envelope(response: httpx2.Response, request_id: int) -> dict[str, Any]:
    if response.headers["content-type"].startswith("application/json"):
        message = response.json()
    else:
        messages = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        message, = [item for item in messages if "id" in item]
    assert message["jsonrpc"] == "2.0"
    assert message["id"] == request_id
    return message


async def discover(client: httpx2.AsyncClient, version: str) -> dict[str, Any]:
    if version == MODERN:
        response = await request(client, "server/discover", {})
        response.raise_for_status()
        return _envelope(response, 7)["result"]
    response = await client.post("/mcp", json={
        **INITIALIZE, "params": {**INITIALIZE["params"], "protocolVersion": version},
    })
    response.raise_for_status()
    result = _envelope(response, INITIALIZE["id"])["result"]
    client.headers["mcp-session-id"] = response.headers["mcp-session-id"]
    client.headers["mcp-protocol-version"] = result["protocolVersion"]
    initialized = await client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    initialized.raise_for_status()
    return result


async def event_rpc(client: httpx2.AsyncClient, method: str, **params: Any) -> dict[str, Any]:
    if "mcp-session-id" not in client.headers:
        headers = {"mcp-name": params["name"]} if "name" in params else {}
        return _envelope(await request(client, method, params, **headers), 7)
    response = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 9, "method": method, "params": params})
    return _envelope(response, 9)


async def call(client: httpx2.AsyncClient, tool: str, **arguments: object) -> dict[str, Any]:
    response = await request(client, "tools/call", {"name": tool, "arguments": arguments}, **{"mcp-name": tool})
    return rpc_result(response)["structuredContent"]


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
