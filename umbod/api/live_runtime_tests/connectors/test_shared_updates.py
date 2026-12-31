import asyncio
import base64
import hashlib
import os
import secrets
import ssl
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx2
import pytest
from fastmcp import Client

from live_runtime_tests.support.deletion import delete_downstream, workspace_client
from live_runtime_tests.support.echo import installed_echo
from live_runtime_tests.support.group_target import group_target
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token

pytestmark = pytest.mark.live_signed_identity

_ENDPOINT = "https://personal-runtime.kind.invalid/mcp"
_CONNECTORS = "/api/admin/connectors"


@pytest.fixture
def provider() -> Iterator[httpx2.Client]:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the verified-user runtime stage")
    context = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=context, timeout=30) as client:
        yield client


def _fixture_token(provider: httpx2.Client) -> str:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    client = {
        "client_id": "kind-personal-client", "resource": _ENDPOINT,
        "redirect_uri": "https://umbod-runtime.kind.invalid/api/oauth/downstream-mcp/callback",
    }
    state = secrets.token_urlsafe(24)
    consent = provider.get("/authorize", params={
        **client, "response_type": "code", "owner": "bob", "state": state,
        "code_challenge_method": "S256", "code_challenge": challenge,
    })
    assert consent.status_code == 302
    callback = parse_qs(urlsplit(consent.headers["location"]).query)
    assert callback["state"] == [state]
    grant = checked(provider.post("/token", data={
        **client, "grant_type": "authorization_code", "code": callback["code"][0], "code_verifier": verifier,
    }))
    return str(grant["access_token"])


@pytest.fixture
def shared_connector(runtime_endpoints: RuntimeEndpoints, provider: httpx2.Client) -> Iterator[dict[str, Any]]:
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=30) as admin:
        created = checked(admin.post(f"{_CONNECTORS}/mcp", json={
            "metadata": {
                "display_name": "Shared update", "capability_description": "Controlled discovery",
                "tool_name_prefix": f"shared{uuid4().hex[:8]}", "public_path": f"/mcp/proxies/shared-{uuid4().hex}",
            },
            "configuration": {
                "endpoint_url": _ENDPOINT, "auth_mode": "static_bearer", "bearer_token": _fixture_token(provider),
            },
        }), 201)
        try:
            yield created
        finally:
            delete_downstream(admin, created["connector_id"])


@pytest.mark.asyncio
async def test_downstream_endpoint_does_not_inherit_public_echo_access(
    runtime_endpoints: RuntimeEndpoints, shared_connector: dict[str, Any], provider: httpx2.Client,
) -> None:
    public = runtime_endpoints.mcp_url
    token = proxy_token(public, runtime_endpoints.bearer_token, provider)
    identifier = shared_connector["connector_id"]
    endpoint = f"{_CONNECTORS}/downstream_mcp/{identifier}"
    capability = {"capability_kind": "tool", "capability_key": "echo_owner"}
    grant = {"connector_id": identifier, **capability}
    with workspace_client(runtime_endpoints) as api:
        echo = installed_echo(api)
        target = group_target(api, "admin")
        checked(api.post(f"{endpoint}/publish"))
        try:
            checked(api.patch(f"{endpoint}/capabilities?include=tools", json={"operations": [{
                "operation": "set_capability_activation", **capability, "activation_status": "enabled",
            }]}))
            target.patch_connectors(api, {"capabilities": [{**grant, "permission_status": "enabled"}]})
            arguments = {"message": "scoped"}
            async with mcp_client(public, token) as client:
                async with asyncio.timeout(15):
                    while not any(tool.name.endswith("_echo_owner") for tool in await client.list_tools()):
                        await asyncio.sleep(0.25)
                assert (await client.call_tool(echo.tool, arguments)).structured_content == {
                    "result": {"instance_name": "Kind", **arguments},
                }
            scoped = public.removesuffix("/mcp") + shared_connector["public_path"]
            async with mcp_client(scoped, token) as client:
                names = {tool.name for tool in await client.list_tools()}
                assert "echo_owner" in names and echo.tool not in names
                denied = await client.call_tool(echo.tool, arguments, raise_on_error=False)
                assert denied.is_error and not denied.structured_content
        finally:
            target.patch_connectors(api, {"capabilities": [{**grant, "permission_status": "disabled"}]})
            checked(api.post(f"{endpoint}/unpublish"))


def test_failed_combined_save_keeps_original_metadata_and_connection(
    shared_connector: dict[str, Any], provider: httpx2.Client,
) -> None:
    identifier = shared_connector["connector_id"]
    headers = {"Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'}
    inventory = f"{_CONNECTORS}/inventory/downstream_mcp/{identifier}"
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as admin:
        original = checked(admin.get(inventory))
        before = checked(provider.get("/control"))["unauthorized"]
        rejection = checked(admin.put(f"{_CONNECTORS}/downstream_mcp/{identifier}/configuration", json={
            "metadata": {"display_name": "Rejected name", "public_path": f"/mcp/proxies/rejected-{uuid4().hex}"},
            "configuration": {"endpoint_url": _ENDPOINT, "auth_mode": "none"},
        }), 422)
        assert rejection["detail"]["code"] == "auth_rejected"
        assert checked(provider.get("/control"))["unauthorized"] > before
        assert checked(admin.get(inventory)) == original


async def _prepare_update(author: Client[Any], identifier: str) -> dict[str, Any]:
    connector = {"connector_kind": "downstream_mcp", "connector_id": identifier}
    inspected = await author.call_tool("admin_inspect", {"request": {
        "operation": "read_connector_configuration", "connector": connector,
    }})
    assert inspected.structured_content is not None
    snapshot = inspected.structured_content["result"]["result"]["setup"]
    prepared = await author.call_tool("admin_apply", {"request": {
        "operation": "update_connector_configuration",
        "proposal": {
            "operation": "configure", "connector": connector, "expected_revision": snapshot["revision"],
            "idempotency_key": str(uuid4()), "configuration": {
                "credential_action": "replace", "authentication": {"auth_type": "static_bearer", "header_type": "basic"},
            },
        },
    }})
    assert prepared.structured_content is not None
    return prepared.structured_content["result"]["result"]


@pytest.mark.asyncio
async def test_corrected_header_is_approved_under_the_original_mcp_setup(
    runtime_endpoints: RuntimeEndpoints, shared_connector: dict[str, Any], provider: httpx2.Client,
) -> None:
    url = runtime_endpoints.admin_mcp_url
    identifier = shared_connector["connector_id"]
    async with mcp_client(url, proxy_token(url, runtime_endpoints.bearer_token, provider)) as author:
        proposal = await _prepare_update(author, identifier)
        setup_id = proposal["setup_id"]
        path = f"/api/admin/connector-proposals/{setup_id}"
        headers = {
            "Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}',
            "Origin": proposal["review_url"].removesuffix(f"/setup/mcp/{setup_id}"),
            "X-Umbod-Web-Request": "1", "Sec-Fetch-Site": "same-origin",
        }
        with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as browser:
            initial = checked(browser.get(path))
            assert initial["authentication"]["header_type"] == "basic"
            assert initial["review_version"] == 0
            before = checked(provider.get("/control"))
            correction = {
                "endpoint_url": _ENDPOINT, "credential_action": "replace",
                "authentication": {**initial["authentication"], "header_type": "bearer"},
            }
            review = checked(browser.post(f"{path}/reprepare", json={**correction, "review_version": 0}))
            assert review["setup_id"] == setup_id and review["expires_at"] == initial["expires_at"]
            assert review["review_version"] == 1 and review["authentication"] == correction["authentication"]
            assert checked(browser.get(path)) == review
            assert checked(provider.get("/control"))["resource_requests"] == before["resource_requests"]
            metadata = {key: review[key] for key in ("capability_description", "tool_name_prefix", "public_path")}
            receipt = checked(browser.post(f"{path}/approve", json={
                **correction, **metadata, "display_name": "Corrected connection", "review_version": review["review_version"],
                "bearer_token": _fixture_token(provider),
            }))
            assert receipt == {"status": "registered", "connector_id": identifier, "authorization_mode": "shared"}
            assert checked(provider.get("/control"))["discoveries"] > before["discoveries"]
            saved = checked(browser.get(f"{_CONNECTORS}/inventory/downstream_mcp/{identifier}"))
            assert saved["display_name"] == "Corrected connection" and saved["header_type"] == "bearer"
        status = await author.call_tool("admin_inspect", {"request": {"operation": "read_setup", "setup_id": setup_id}})
        assert status.structured_content is not None
        result = status.structured_content["result"]["result"]
        assert result["status"] == "registered" and result["connector_id"] == identifier
