from base64 import urlsafe_b64encode
from hashlib import sha256
from secrets import token_urlsafe
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
from fastmcp.client.transports import StreamableHttpTransport
from starlette.applications import Starlette


async def local_oauth_transport(app: Starlette, origin: str) -> StreamableHttpTransport:
    def create_http_client(**kwargs: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), **kwargs)

    token = await local_session(app, origin)
    return StreamableHttpTransport(
        f"{origin}/mcp", headers={"Authorization": f"Bearer {token}"}, httpx_client_factory=create_http_client,
    )


async def local_session(app: Starlette, origin: str) -> str:
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app)) as client:
        return await authorize_local_mcp(client, origin)


async def authorize_local_mcp(client: httpx2.AsyncClient, mcp_origin: str) -> str:
    metadata = (await client.get(f"{mcp_origin}/.well-known/oauth-authorization-server")).raise_for_status().json()
    redirect_uri = "http://127.0.0.1:49152/callback"
    registration = await client.post(metadata["registration_endpoint"], json={
        "redirect_uris": [redirect_uri], "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code"], "response_types": ["code"],
    })
    client_id = registration.raise_for_status().json()["client_id"]
    verifier = token_urlsafe(48)
    state = token_urlsafe(24)
    authorization = await client.get(metadata["authorization_endpoint"], params={
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
        "resource": f"{mcp_origin}/mcp", "state": state, "code_challenge_method": "S256",
        "code_challenge": urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("="),
    }, follow_redirects=False)
    assert authorization.is_redirect
    query = parse_qs(urlsplit(authorization.headers["location"]).query)
    assert query["state"] == [state]
    code, = query["code"]
    token = await client.post(metadata["token_endpoint"], data={
        "grant_type": "authorization_code", "client_id": client_id, "redirect_uri": redirect_uri,
        "code": code, "code_verifier": verifier, "resource": f"{mcp_origin}/mcp",
    })
    return token.raise_for_status().json()["access_token"]
