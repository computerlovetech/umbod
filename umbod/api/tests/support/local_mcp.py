"""Check the first MCP calls against an isolated Local mode release instance."""

import asyncio
from base64 import urlsafe_b64encode
from hashlib import sha256
from secrets import token_urlsafe
from urllib.parse import parse_qs, urlsplit

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport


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


async def check_first_calls(ui_origin: str, mcp_origin: str) -> None:
    async with asyncio.timeout(30):
        async with httpx2.AsyncClient(base_url=ui_origin, headers={"Origin": ui_origin}) as rest:
            token = await authorize_local_mcp(rest, mcp_origin)
        transport = StreamableHttpTransport(f"{mcp_origin}/mcp", headers={"Authorization": f"Bearer {token}"})
        async with Client(transport) as agent:
            names = {tool.name for tool in await agent.list_tools()}
            required = {"filesystem_browse", "portable_connector_list_drafts"}
            assert required <= names, f"Missing Local mode tools: {required - names}"
            home = await agent.call_tool("filesystem_browse", {"operation": "home"})
            assert home.structured_content["result"]["node"]["id"]
            assert home.structured_content["result"]["node"]["name"]
            drafts = await agent.call_tool("portable_connector_list_drafts", {})
            assert drafts.structured_content["drafts"] == []
