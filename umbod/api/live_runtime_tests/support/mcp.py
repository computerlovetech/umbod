import base64
import hashlib
import html
import re
import secrets
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx2
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport



def checked(response: httpx2.Response, status: int = 200) -> dict[str, Any]:
    assert response.status_code == status, f"Unexpected HTTP status {response.status_code}"
    return response.json() if response.content else {}


_PROTOCOL = "2026-07-28"


def event_request(client: httpx2.Client, method: str, **params: Any) -> dict[str, Any]:
    headers = {"Mcp-Method": method, "MCP-Protocol-Version": _PROTOCOL, "Accept": "application/json, text/event-stream"}
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": _PROTOCOL,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    body = {"jsonrpc": "2.0", "id": uuid4().hex, "method": method, "params": params}
    return checked(client.post(str(client.base_url).rstrip("/"), headers=headers, json=body))["result"]


def proxy_token(
    url: str, token: str, fixture: httpx2.Client, *, selected_groups: tuple[str, ...] = (),
) -> str:
    redirect_uri = "http://127.0.0.1:29876/callback"
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    with httpx2.Client(base_url=url.removesuffix("/mcp"), follow_redirects=False, timeout=30) as proxy:
        registration = checked(proxy.post("/register", json={"client_name": "Kind controlled identity client", "redirect_uris": [redirect_uri], "grant_types": ["authorization_code"], "response_types": ["code"], "token_endpoint_auth_method": "none"}), 201)
        state = secrets.token_urlsafe(24)
        response = proxy.get("/authorize", params={"client_id": registration["client_id"], "redirect_uri": redirect_uri, "response_type": "code", "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
        for _ in range(6):
            if response.status_code in (302, 303, 307):
                location = urlsplit(response.headers["location"])
                if location.hostname == "identity.personal-runtime.kind.invalid":
                    identity = fixture.get(location.path + "?" + location.query, headers={"Host": "identity.personal-runtime.kind.invalid", "Authorization": "Bearer " + token})
                    assert identity.status_code == 302
                    location = urlsplit(identity.headers["location"])
                if location.hostname == "127.0.0.1" and location.port == 29876:
                    parameters = parse_qs(location.query)
                    assert parameters["state"] == [state]
                    exchanged = checked(proxy.post("/token", data={"grant_type": "authorization_code", "client_id": registration["client_id"], "redirect_uri": redirect_uri, "code": parameters["code"][0], "code_verifier": verifier}))
                    access_token = str(exchanged["access_token"])
                    path = Path(os.environ["UMBOD_TEST_PERSONAL_PROXY_TOKENS"])
                    path.touch(mode=0o600)
                    with path.open("a") as saved:
                        saved.write(access_token + "\n")
                    return access_token
                cookie = "; ".join(f"{item.name}={item.value}" for item in proxy.cookies.jar)
                response = proxy.get(location.path + "?" + location.query, headers={"Cookie": cookie})
            else:
                assert response.status_code == 200
                fields = {name: html.unescape(value) for name, value in re.findall(r'name="([^"]+)" value="([^"]*)"', response.text)}
                assert "csrf_token" in fields
                fields["action"] = "approve"
                cookie = "; ".join(f"{item.name}={item.value}" for item in proxy.cookies.jar)
                action = re.search(r'<form[^>]*action="([^"]*)"', response.text)
                assert action is not None
                form_action = urlsplit(html.unescape(action.group(1)))
                target = response.request.url
                if form_action.path:
                    target = target.copy_with(path=form_action.path, query=form_action.query.encode())
                form_data: dict[str, str | tuple[str, ...]] = dict(fields)
                if target.params.get("group") == "1":
                    form_data["group_scope"] = (
                        tuple(f"one:{group}" for group in selected_groups) if selected_groups else "all"
                    )
                response = proxy.post(target, data=form_data, headers={"Cookie": cookie})
        raise AssertionError("Controlled upstream OAuth flow did not finish")


def mcp_client(url: str, token: str) -> Client[Any]:
    return Client(StreamableHttpTransport(url, headers={"Authorization": "Bearer " + token}))
