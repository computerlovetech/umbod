from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import httpx2
import pytest
from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken

from tests.umbod.mcp.test_http_transport import HEADERS
from tests.umbod.mcp.test_public_group_membership import build_test_server
from umbod.config import AppConfig
from umbod.core.permissions import InMemoryGroupConnectorToolPermissions
from umbod.core.persistence import PersistenceRuntime
from umbod.mcp.http_transport import create_mcp_http_app


_VERSION = "2026-07-28"
INBOX = "messaging.inbox.message_received"
CHANNEL = "messaging.channel.message_received"
FEED = "messaging.feed.event_published"
GROUP = "internal"
CLAIM = "permission_groups"
ISSUER = "https://login.microsoftonline.com/tenant/v2.0"


@asynccontextmanager
async def create_replica(
    settings: AppConfig, runtime: PersistenceRuntime, patch: pytest.MonkeyPatch,
) -> AsyncIterator[httpx2.AsyncClient]:
    permissions = InMemoryGroupConnectorToolPermissions(group_claim_fields=(CLAIM,))
    server = await build_test_server(settings, runtime, permissions)

    async def verify_token(value: str) -> AccessToken:
        return AccessToken(token=value, client_id="mcp-client", scopes=["read"], claims={
            **({} if value == "no-issuer" else {"iss": "https://other.example" if value == "foreign" else ISSUER}),
            "sub": "member" if value == "foreign" else value,
            CLAIM: [GROUP] if value == "outsider" else ["external"],
        })

    patch.setattr(server.auth, "verify_token", verify_token)
    async with http_client(server, "member") as client:
        yield client


@asynccontextmanager
async def http_client(server: FastMCP, bearer: str) -> AsyncIterator[httpx2.AsyncClient]:
    app = create_mcp_http_app(server, path="/mcp", max_request_body_bytes=4096)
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
