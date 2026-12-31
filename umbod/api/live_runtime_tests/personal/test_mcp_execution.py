import asyncio
import hashlib
from contextlib import ExitStack, asynccontextmanager, contextmanager
from functools import partial
from collections.abc import AsyncIterator, Iterator
import json
import os
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx2
import pytest
from fastmcp import Client

from live_runtime_tests.support.group_target import GroupTarget, group_target
from live_runtime_tests.support.deletion import delete_downstream, delete_group
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.exposure import change_exposure, visible_search_matches
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token
from live_runtime_tests.support.provider_group_mappings import MAPPINGS, restore_mappings

ISSUER = "https://personal-runtime.kind.invalid"
INITIAL_TOOLS = ("echo_owner", "exclusive_alice")


@contextmanager
def personal_clients(
    endpoints: RuntimeEndpoints, fixture: httpx2.Client, client_configuration: dict[str, Any] | None = None,
) -> Iterator[tuple[httpx2.Client, httpx2.Client, str, GroupTarget]]:
    with httpx2.Client(
        base_url=endpoints.api_base_url, headers={"Authorization": f"Bearer {endpoints.bearer_token}"}, timeout=90,
    ) as alice, httpx2.Client(
        base_url=endpoints.api_base_url, headers={"Authorization": "Bearer " + os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}, timeout=90,
    ) as bob:
        target = group_target(alice, "admin")
        before = checked(fixture.get("/control"))
        created = checked(alice.post("/api/admin/connectors/mcp/personal-oauth", json={"metadata": {"display_name": "Controlled personal runtime", "capability_description": "Controlled TLS interoperability", "public_path": "/mcp/proxies/runtime-" + uuid4().hex[:20]}, "configuration": {"endpoint_url": ISSUER + "/mcp", "oauth_configuration": {"requested_scopes": ["read"], "client": client_configuration if client_configuration is not None else {"kind": "preconfigured_public", "issuer_url": ISSUER, "client_id": "kind-personal-client"}}}}), 201)
        connector_id = created["connector"]["connector_id"]
        try:
            assert_validated_setup(created)
            checked(alice.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish"))
            grant_connector(alice, target, connector_id, "enabled")
            for client in (alice, bob):
                checked(client.put(f"/api/me/connectors/mcp/{connector_id}/enablement", json={"enabled": True}))
            assert checked(fixture.get("/control")) == {**before, "metadata_requests": before["metadata_requests"] + 1}
            yield alice, bob, connector_id, target
        finally:
            target.patch_connectors(alice, {
                "connectors": [{"connector_id": connector_id, "permission_status": "disabled"}],
                "capabilities": tool_grants(connector_id, "disabled", (*INITIAL_TOOLS, "post_invoice")),
            })
            checked(alice.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/unpublish"))
            delete_downstream(alice, connector_id)


def assert_validated_setup(overview: dict[str, Any]) -> None:
    assert overview["outcome"] == "ready"
    assert overview["setup"]["policy_revision"] == overview["policy"]["revision"]
    result = overview["setup"]
    assert result["state"]["status"] == "validated"
    assert result["state"]["result"]["scope_source"] == "not_checked"
    assert result["state"]["result"]["returned_scopes"] == []


def tool_grants(connector_id: str, status: str, names: tuple[str, ...]) -> list[dict[str, str]]:
    return [
        {"connector_id": connector_id, "capability_kind": "tool", "capability_key": name, "permission_status": status}
        for name in names
    ]


def grant_connector(client: httpx2.Client, target: GroupTarget, connector_id: str, status: str) -> None:
    target.patch_connectors(client, {
        "connectors": [{"connector_id": connector_id, "permission_status": status}],
    })


def grant_tools(client: httpx2.Client, target: GroupTarget, connector_id: str, status: str, *names: str) -> None:
    target.patch_connectors(client, {"capabilities": tool_grants(connector_id, status, names)})


def authorize(
    client: httpx2.Client, fixture: httpx2.Client, connector_id: str, owner: str,
    callback_client: httpx2.Client | None = None,
) -> str:
    personal = f"/api/me/connectors/mcp/{connector_id}"
    started = checked(client.post(personal + "/oauth/attempts", json={}), 201)
    authorization = urlsplit(started["authorization_url"])
    consent = fixture.get(authorization.path + "?" + authorization.query + "&owner=" + owner)
    assert consent.status_code == 302
    callback = urlsplit(consent.headers["location"])
    assert callback.hostname == "umbod-runtime.kind.invalid"
    callback_worker = callback_client if callback_client is not None else client
    response = callback_worker.get(callback.path + "?" + callback.query, follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "Sign-in complete" in response.text
    assert "Return to Umbod" in response.text
    assert "/dashboard" in response.text
    assert "unsafe-inline" not in response.headers["content-security-policy"]
    callback_parameters = parse_qs(callback.query)
    for parameter in ("code", "state"):
        assert callback_parameters[parameter][0] not in response.text
    selection = checked(client.get(personal))
    assert selection["has_authorization"] is True
    replay = client.get(callback.path + "?" + callback.query, follow_redirects=False)
    assert replay.status_code == 400
    assert replay.headers["content-type"].startswith("text/html")
    assert replay.headers["cache-control"] == "no-store"
    assert "Return to Umbod" in replay.text
    return parse_qs(authorization.query)["client_id"][0]


def policy_url(connector_id: str) -> str:
    return f"/api/admin/connectors/mcp/{connector_id}/personal-tools"


def candidates(client: httpx2.Client, connector_id: str) -> list[dict[str, Any]]:
    response = client.get(policy_url(connector_id))
    result = checked(response)
    for private_value in ("kind-ci", "kind-member", "kind-personal-downstream-token-", "kind-personal-refresh-token-"):
        if private_value in response.text:
            pytest.fail("Personal candidate review leaked a user identity or OAuth credential")
    return result["candidates"]


def candidate_name(candidate: dict[str, Any]) -> str:
    return candidate["contract"]["identity"]["downstream_name"]


def activate(client: httpx2.Client, connector_id: str, status: str, *names: str) -> None:
    url = policy_url(connector_id)
    current = checked(client.get(url))
    operations = []
    for name in names:
        candidate, = [
            item for item in current["candidates"]
            if candidate_name(item) == name and item["activation_status"] != status
        ]
        operations.append({"capability_key": name, "fingerprint": candidate["fingerprint"], "activation_status": status})
    checked(client.put(url, json={"expected_revision": current["revision"], "operations": operations}))


def enable_initial_tools(client: httpx2.Client, target: GroupTarget, connector_id: str) -> None:
    activate(client, connector_id, "enabled", *INITIAL_TOOLS)
    grant_tools(client, target, connector_id, "enabled", *INITIAL_TOOLS)


def discovery_authorization_state(client: httpx2.Client, personal: str) -> str:
    try:
        health = client.get(personal + "/authorization", timeout=3)
        health.raise_for_status()
        body = health.json()
    except (httpx2.HTTPError, ValueError):
        return "unavailable"
    state = body.get("state") if isinstance(body, dict) else None
    if isinstance(state, str) and state in {
        "not_authorized", "authorized", "expired", "unsupported", "reconnect_required", "refreshing",
    }:
        return state
    return "unavailable"


def discover(client: httpx2.Client, connector_id: str) -> None:
    personal = f"/api/me/connectors/mcp/{connector_id}"
    response = client.post(personal + "/tools/discovery", json={})
    if response.status_code == 409:
        state = discovery_authorization_state(client, personal)
        pytest.fail(f"Personal tool discovery returned 409; authorization state: {state}")
    checked(response, 204)


async def find_tool(client: Client[Any], suffix: str) -> str:
    for _ in range(40):
        names = [tool.name for tool in await client.list_tools() if tool.name.endswith(suffix)]
        if len(names) == 1:
            return names[0]
        await asyncio.sleep(0.25)
    raise AssertionError("Discovered personal tool did not become available")


async def wait_until_tool_hidden(client: Client[Any], name: str) -> None:
    for _ in range(40):
        if not any(tool.name == name for tool in await client.list_tools()):
            return
        await asyncio.sleep(0.25)
    raise AssertionError("Revoked personal tool remained visible")


async def denied(client: Client[Any], name: str, fixture: httpx2.Client) -> None:
    before = checked(fixture.get("/control"))["forwarded"]
    result = await client.call_tool(name, {"message": "same-arguments"}, raise_on_error=False)
    assert result.is_error is True
    assert result.structured_content is None
    assert checked(fixture.get("/control"))["forwarded"] == before


def assert_recovery_link(message: str, connector_id: str) -> None:
    destination = urlsplit(message.split("Open ", 1)[1].split(" ", 1)[0])
    assert destination.scheme in ("https", "http")
    assert destination.hostname
    assert destination.username is None
    assert destination.password is None
    assert destination.path == "/connectors"
    assert parse_qs(destination.query) == {"connector": [f"downstream_mcp:{connector_id}"]}
    assert destination.fragment == ""


async def recovery_required(client: Client[Any], name: str, fixture: httpx2.Client, connector_id: str, instruction: str) -> None:
    before = checked(fixture.get("/control"))
    assert any(tool.name == name for tool in await client.list_tools())
    result = await client.call_tool(name, {"message": "same-arguments"}, raise_on_error=False)
    assert result.is_error is True
    assert result.structured_content is None
    message = " ".join(item.text for item in result.content if item.type == "text")
    assert instruction in message
    assert_recovery_link(message, connector_id)
    after = checked(fixture.get("/control"))
    for counter in ("forwarded", "calls", "refreshes", "exchanges", "discoveries"):
        assert after[counter] == before[counter]


async def owner_result(client: Client[Any], name: str, owner: str) -> None:
    result = await client.call_tool(name, {"message": "same-arguments"})
    payload = result.structured_content
    if payload is None:
        payload = json.loads(result.content[0].text)
    assert payload == {"owner": owner, "message": "same-arguments"}


async def assert_private_inventory(client: Client[Any], owner: str, expected: tuple[str, ...]) -> None:
    tools = [tool for tool in await client.list_tools() if tool.name.endswith((*INITIAL_TOOLS, "post_invoice"))]
    assert len(tools) == len(expected)
    for suffix in expected:
        tool = next(tool for tool in tools if tool.name.endswith(suffix))
        description = {"echo_owner": f"Private inventory for {owner}", "exclusive_alice": "Private Alice inventory"}[suffix]
        assert tool.description == description
        assert tool.input_schema["properties"]["message"]["type"] == "string"
        assert tool.input_schema["required"] == ["message"]
        assert tool.output_schema is not None
        assert tool.output_schema["type"] == "object"


async def assert_live_revocation(
    alice: httpx2.Client, target: GroupTarget, fixture: httpx2.Client, connector_id: str, a: Client[Any], b: Client[Any],
) -> None:
    name = await find_tool(a, "echo_owner")
    for change in (partial(activate, alice), partial(grant_tools, alice, target)):
        change(connector_id, "disabled", "echo_owner")
        await denied(a, name, fixture)
        await denied(b, name, fixture)
        await wait_until_tool_hidden(a, name)
        await wait_until_tool_hidden(b, name)
        change(connector_id, "enabled", "echo_owner")
        assert await find_tool(a, "echo_owner") == name
        assert await find_tool(b, "echo_owner") == name
        await owner_result(a, name, "alice")
        await owner_result(b, name, "bob")
    grant_connector(alice, target, connector_id, "disabled")
    await denied(a, name, fixture)
    await denied(b, name, fixture)
    await wait_until_tool_hidden(b, name)
    personal = f"/api/me/connectors/mcp/{connector_id}"
    assert alice.put(personal + "/enablement", json={"enabled": True}).status_code == 404
    grant_connector(alice, target, connector_id, "enabled")
    assert await find_tool(a, "echo_owner") == name
    assert await find_tool(b, "echo_owner") == name
    await owner_result(a, name, "alice")
    await owner_result(b, name, "bob")


@asynccontextmanager
async def shared_tool(
    endpoints: RuntimeEndpoints, fixture: httpx2.Client,
) -> AsyncIterator[tuple[httpx2.Client, httpx2.Client, str, GroupTarget, Client[Any], Client[Any], str]]:
    with personal_clients(endpoints, fixture) as (alice, bob, connector_id, target), ExitStack() as cleanup:
        for client, owner in ((alice, "alice"), (bob, "bob")):
            cleanup.callback(fixture.post, "/control", json={"owner": owner, "mode": "normal"})
            authorize(client, fixture, connector_id, owner)
            discover(client, connector_id)
        enable_initial_tools(alice, target, connector_id)
        second = os.environ["UMBOD_TEST_MCP_B_URL"]
        alice_token = proxy_token(endpoints.mcp_url, endpoints.bearer_token, fixture)
        bob_token = proxy_token(second, os.environ["UMBOD_TEST_BEARER_TOKEN_B"], fixture)
        async with mcp_client(endpoints.mcp_url, alice_token) as a, mcp_client(second, bob_token) as b:
            name = await find_tool(a, "echo_owner")
            assert await find_tool(b, "echo_owner") == name
            await owner_result(a, name, "alice")
            await owner_result(b, name, "bob")
            yield alice, bob, connector_id, target, a, b, name


@pytest.mark.asyncio
@pytest.mark.live_signed_identity
async def test_switching_revision_rejects_cached_calls_only_for_the_superseded_inventory(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    fixture = personal_provider
    async with shared_tool(runtime_endpoints, fixture) as (alice, bob, connector_id, _, a, b, name):
        checked(fixture.post("/control", json={"owner": "bob", "mode": "editorial"}))
        discover(bob, connector_id)
        await owner_result(b, name, "bob")
        original, = [item for item in candidates(alice, connector_id) if candidate_name(item) == "echo_owner"]
        assert original["activation_status"] == "enabled"

        checked(fixture.post("/control", json={"owner": "bob", "mode": "change_echo"}))
        await denied(b, name, fixture)
        discover(bob, connector_id)
        await denied(b, name, fixture)
        await wait_until_tool_hidden(b, name)
        await owner_result(a, name, "alice")
        revisions = [item for item in candidates(alice, connector_id) if candidate_name(item) == "echo_owner"]
        assert len(revisions) == 2
        pending, = [item for item in revisions if item["activation_status"] == "disabled"]
        assert pending["fingerprint"] != original["fingerprint"]
        assert pending["contract"]["input_schema"]["properties"]["message"]["minLength"] == 1
        activate(alice, connector_id, "enabled", "echo_owner")
        await denied(a, name, fixture)
        await wait_until_tool_hidden(a, name)
        assert await find_tool(b, "echo_owner") == name
        await owner_result(b, name, "bob")
        active = [item["fingerprint"] for item in candidates(alice, connector_id)
                  if candidate_name(item) == "echo_owner" and item["activation_status"] == "enabled"]
        assert active == [pending["fingerprint"]]


@pytest.mark.asyncio
@pytest.mark.live_signed_identity
async def test_rediscovery_restores_unavailable_tool_without_new_approval_or_grants(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    fixture = personal_provider
    async with shared_tool(runtime_endpoints, fixture) as (alice, bob, connector_id, target, a, b, name):
        checked(fixture.post("/control", json={"owner": "alice", "mode": "lose_echo"}))
        discover(alice, connector_id)
        await denied(a, name, fixture)
        await wait_until_tool_hidden(a, name)
        await owner_result(b, name, "bob")
        checked(bob.delete(f"/api/me/connectors/mcp/{connector_id}/authorization"), 204)
        await denied(b, name, fixture)
        retained, = [item for item in candidates(alice, connector_id) if candidate_name(item) == "echo_owner"]
        assert retained["available"] is True
        assert retained["activation_status"] == "enabled"
        checked(fixture.post("/control", json={"owner": "alice", "mode": "normal"}))
        discover(alice, connector_id)
        assert await find_tool(a, "echo_owner") == name
        await owner_result(a, name, "alice")
        checked(fixture.post("/control", json={"owner": "alice", "mode": "add_tool"}))
        discover(alice, connector_id)
        assert await find_tool(a, "echo_owner") == name
        await owner_result(a, name, "alice")
        added = name.removesuffix("echo_owner") + "post_invoice"
        await denied(a, added, fixture)
        await assert_private_inventory(a, "alice", INITIAL_TOOLS)
        current = candidates(alice, connector_id)
        assert sorted(map(candidate_name, current)) == sorted((*INITIAL_TOOLS, "post_invoice"))
        assert [candidate_name(item) for item in current if item["activation_status"] == "disabled"] == ["post_invoice"]
        activate(alice, connector_id, "enabled", "post_invoice")
        await denied(a, added, fixture)
        grant_tools(alice, target, connector_id, "enabled", "post_invoice")
        assert await find_tool(a, "post_invoice") == added
        await owner_result(a, added, "alice")


@contextmanager
def mapped_member(admin: httpx2.Client, connector_id: str) -> Iterator[tuple[httpx2.Client, GroupTarget]]:
    group = "sales-" + uuid4().hex[:12]
    groups = "/api/admin/groups"
    original = checked(admin.get(MAPPINGS))
    with ExitStack() as cleanup:
        checked(admin.post(groups, json={"group_id": group}), 204)
        cleanup.callback(delete_group, admin, group)
        saved = checked(admin.patch(MAPPINGS, json={
            "operation": "edit", "expected_revision": original["revision"],
            "add": [{"external_value": "members", "group_id": group}],
        }))
        cleanup.callback(restore_mappings, admin, original, saved["revision"])
        target = group_target(admin, group)
        cleanup.callback(target.patch_connectors, admin, {
            "connectors": [{"connector_id": connector_id, "permission_status": "disabled"}],
            "capabilities": tool_grants(connector_id, "disabled", ("echo_owner",)),
        })
        member = cleanup.enter_context(httpx2.Client(
            base_url=admin.base_url, timeout=30,
            headers={"Authorization": "Bearer " + os.environ["UMBOD_TEST_MEMBER_BEARER_TOKEN"]},
        ))
        yield member, target


async def search(client: Client[Any], operation: str) -> set[str]:
    response = await client.call_tool("search_tools", {"query": operation})
    assert response.structured_content is not None
    return {match["tool_name"] for match in response.structured_content["matches"]
            if match["operation_name"] == operation}


async def wait_for_match(client: Client[Any], operation: str) -> str:
    async with asyncio.timeout(10):
        while not (matches := await search(client, operation)):
            await asyncio.sleep(0.25)
    name, = matches
    return name


@pytest.mark.asyncio
@pytest.mark.live_deferred
async def test_deferred_search_and_calls_require_independent_connector_and_tool_grants(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    fixture = personal_provider
    with (
        personal_clients(runtime_endpoints, fixture) as (admin, _, connector_id, target),
        mapped_member(admin, connector_id) as (member, sales_target),
        ExitStack() as cleanup,
    ):
        for owner in ("alice", "bob"):
            checked(fixture.post("/control", json={"owner": owner, "mode": "add_tool"}))
            cleanup.callback(fixture.post, "/control", json={"owner": owner, "mode": "normal"})
        authorize(admin, fixture, connector_id, "alice")
        discover(admin, connector_id)
        activate(admin, connector_id, "enabled", "echo_owner", "post_invoice")
        grant_tools(admin, target, connector_id, "enabled", "echo_owner", "post_invoice")
        sales_target.patch_connectors(admin, {"capabilities": tool_grants(connector_id, "enabled", ("echo_owner",))})
        personal = f"/api/me/connectors/mcp/{connector_id}"
        assert member.put(personal + "/enablement", json={"enabled": True}).status_code == 404
        sales_target.patch_connectors(admin, {"connectors": [{"connector_id": connector_id, "permission_status": "enabled"}]})
        checked(member.put(personal + "/enablement", json={"enabled": True}))
        authorize(member, fixture, connector_id, "bob")
        discover(member, connector_id)

        current = checked(admin.get(policy_url(connector_id)))
        post, = [item for item in current["candidates"] if candidate_name(item) == "post_invoice"]
        change = {"capability_key": "post_invoice", "fingerprint": post["fingerprint"], "activation_status": "disabled"}
        assert member.put(policy_url(connector_id), json={
            "expected_revision": current["revision"], "operations": [change],
        }).status_code == 403
        assert checked(admin.get(policy_url(connector_id))) == current
        assert sales_target.request_connectors(member, {
            "capabilities": tool_grants(connector_id, "enabled", ("post_invoice",)),
        }).status_code == 403

        url = runtime_endpoints.mcp_url
        admin_token = proxy_token(url, runtime_endpoints.bearer_token, fixture)
        member_token = proxy_token(url, os.environ["UMBOD_TEST_MEMBER_BEARER_TOKEN"], fixture)
        async with mcp_client(url, admin_token) as accounting, mcp_client(url, member_token) as sales:
            echo = await find_tool(sales, "echo_owner")
            posting = await find_tool(accounting, "post_invoice")
            await change_exposure(
                admin, "downstream_mcp", connector_id, (target, sales_target), "direct", "deferred", (sales, echo), (accounting, posting),
            )
            assert await wait_for_match(sales, "echo_owner") == echo
            assert await wait_for_match(accounting, "post_invoice") == posting
            assert await search(sales, "post_invoice") == set()
            arguments = {"message": "same-arguments"}
            for client, name, owner in ((sales, echo, "bob"), (accounting, posting, "alice")):
                result = await client.call_tool("execute_tool", {"tool_name": name, "arguments": arguments})
                assert result.structured_content == {"owner": owner, **arguments}
            before = checked(fixture.get("/control"))["forwarded"]
            denied_post = await sales.call_tool(
                "execute_tool", {"tool_name": posting, "arguments": arguments}, raise_on_error=False,
            )
            assert denied_post.is_error
            assert checked(fixture.get("/control"))["forwarded"] == before
            sales_target.patch_connectors(admin, {"capabilities": tool_grants(connector_id, "disabled", ("echo_owner",))})
            revoked = await sales.call_tool(
                "execute_tool", {"tool_name": echo, "arguments": arguments}, raise_on_error=False,
            )
            assert revoked.is_error
            assert checked(fixture.get("/control"))["forwarded"] == before
            async with asyncio.timeout(10):
                while any(match["operation_name"] == "echo_owner" for match in await visible_search_matches(sales, query="echo_owner")):
                    await asyncio.sleep(0.25)
            assert echo not in {tool.name for tool in await sales.list_tools()}
            await change_exposure(
                admin, "downstream_mcp", connector_id, (target, sales_target), "deferred", "direct", (accounting, posting),
            )


def public_callback(client: httpx2.Client, path: str, query: str) -> httpx2.Response:
    client.cookies.clear()
    return client.get(path + "?" + query)


@pytest.mark.parametrize("metadata_mode", ("issuer_omitted", "issuer_false"))
@pytest.mark.live_signed_identity
def test_issuer_bound_callback_accepts_absent_issuer_without_route_downgrade(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client, metadata_mode: str,
) -> None:
    fixture = personal_provider
    with personal_clients(runtime_endpoints, fixture) as (alice, _, connector_id, _), httpx2.Client(
        base_url=runtime_endpoints.api_base_url, follow_redirects=False, timeout=30,
    ) as anonymous:
        before = checked(fixture.post("/control", json={"owner": "metadata", "mode": metadata_mode}))
        try:
            personal = f"/api/me/connectors/mcp/{connector_id}"
            started = checked(alice.post(personal + "/oauth/attempts", json={}), 201)
            authorization = urlsplit(started["authorization_url"])
            expected_path = "/api/oauth/downstream-mcp/callback/issuer/" + hashlib.sha256(ISSUER.encode("utf-8")).hexdigest()
            assert parse_qs(authorization.query)["redirect_uri"] == ["https://umbod-runtime.kind.invalid" + expected_path]
            consent = fixture.get(authorization.path + "?" + authorization.query + "&owner=alice")
            assert consent.status_code == 302
            callback = urlsplit(consent.headers["location"])
            assert callback.path == expected_path
            assert set(parse_qs(callback.query)) == {"code", "state"}
            attempt_url = personal + "/oauth/attempts/" + started["attempt_id"]
            wrong_paths = ("/api/oauth/downstream-mcp/callback", "/api/oauth/downstream-mcp/callback/issuer/" + "0" * 64)
            for wrong_path in wrong_paths:
                assert public_callback(anonymous, wrong_path, callback.query).status_code == 400
                assert checked(alice.get(attempt_url))["status"] == "pending"
            assert public_callback(anonymous, callback.path, callback.query + "&iss=" + ISSUER + "/").status_code == 400
            assert checked(alice.get(attempt_url))["status"] == "pending"
            assert checked(fixture.get("/control"))["exchanges"] == before["exchanges"]
            assert public_callback(anonymous, callback.path, callback.query).status_code == 200
            assert checked(alice.get(attempt_url))["status"] == "completed"
            assert checked(alice.get(personal + "/authorization"))["state"] == "authorized"
            assert checked(fixture.get("/control"))["exchanges"] == before["exchanges"] + 1
            assert public_callback(anonymous, callback.path, callback.query).status_code == 400
            assert checked(fixture.get("/control"))["exchanges"] == before["exchanges"] + 1
            checked(alice.post(personal + "/authorization/refresh", json={}))
            assert checked(fixture.get("/control"))["refreshes"] == before["refreshes"] + 1
        finally:
            checked(fixture.post("/control", json={"owner": "metadata", "mode": "normal"}))


async def wait_for_expiry(client: httpx2.Client, personal: str) -> None:
    async with asyncio.timeout(12):
        while checked(client.get(personal + "/authorization"))["state"] != "expired":
            await asyncio.sleep(0.1)


@asynccontextmanager
async def expired_tool(
    endpoints: RuntimeEndpoints, fixture: httpx2.Client,
) -> AsyncIterator[tuple[httpx2.Client, str, Client[Any], str]]:
    with personal_clients(endpoints, fixture) as (alice, _, connector_id, target):
        token = proxy_token(endpoints.mcp_url, endpoints.bearer_token, fixture)
        async with mcp_client(endpoints.mcp_url, token) as client:
            checked(fixture.post("/control", json={"owner": "alice", "mode": "short_lived"}))
            try:
                authorize(alice, fixture, connector_id, "alice")
                before = checked(fixture.get("/control"))
                discover(alice, connector_id)
                enable_initial_tools(alice, target, connector_id)
                name = await find_tool(client, "echo_owner")
                await wait_for_expiry(alice, f"/api/me/connectors/mcp/{connector_id}")
                assert checked(fixture.get("/control"))["refreshes"] == before["refreshes"]
                yield alice, connector_id, client, name
            finally:
                checked(fixture.post("/control", json={"owner": "alice", "mode": "normal"}))


def assert_one_renewal(fixture: httpx2.Client, before: dict[str, int], executions: int) -> dict[str, int]:
    after = checked(fixture.get("/control"))
    assert after["refreshes"] == before["refreshes"] + 1
    assert after["token_requests"] == before["token_requests"] + 1
    assert after["exchanges"] == before["exchanges"]
    assert after["forwarded"] == before["forwarded"] + executions
    assert after["calls"] == before["calls"] + executions
    return after


@pytest.mark.asyncio
@pytest.mark.live_signed_identity
async def test_expired_inventory_lists_passively_then_invocation_renews_and_executes_once(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    fixture = personal_provider
    async with expired_tool(runtime_endpoints, fixture) as (alice, connector_id, client, name):
        before = checked(fixture.get("/control"))
        for _ in range(3):
            await assert_private_inventory(client, "alice", INITIAL_TOOLS)
            assert checked(alice.get(f"/api/me/connectors/mcp/{connector_id}/authorization"))["state"] == "expired"
        assert checked(fixture.get("/control")) == before

        await owner_result(client, name, "alice")
        after = assert_one_renewal(fixture, before, executions=1)
        assert after["unauthorized"] == before["unauthorized"]
        assert after["discoveries"] > before["discoveries"]
        assert checked(alice.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is True


@pytest.mark.asyncio
@pytest.mark.live_signed_identity
async def test_expired_first_explicit_load_renews_and_discovers_once(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    fixture = personal_provider
    with personal_clients(runtime_endpoints, fixture) as (alice, _, connector_id, _):
        checked(fixture.post("/control", json={"owner": "alice", "mode": "short_lived"}))
        try:
            authorize(alice, fixture, connector_id, "alice")
        finally:
            checked(fixture.post("/control", json={"owner": "alice", "mode": "normal"}))
        before = checked(fixture.get("/control"))
        await wait_for_expiry(alice, f"/api/me/connectors/mcp/{connector_id}")
        assert checked(fixture.get("/control")) == before
        discover(alice, connector_id)
        after = assert_one_renewal(fixture, before, executions=0)
        assert after["discoveries"] == before["discoveries"] + 1
        assert after["unauthorized"] == before["unauthorized"]
        assert sorted(map(candidate_name, candidates(alice, connector_id))) == sorted(INITIAL_TOOLS)


@pytest.mark.asyncio
@pytest.mark.live_signed_identity
async def test_renewal_does_not_dispatch_or_approve_changed_contract(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    fixture = personal_provider
    async with expired_tool(runtime_endpoints, fixture) as (alice, connector_id, client, name):
        before = checked(fixture.post("/control", json={"owner": "alice", "mode": "change_echo"}))
        await denied(client, name, fixture)
        after = assert_one_renewal(fixture, before, executions=0)
        assert after["discoveries"] > before["discoveries"]
        await wait_until_tool_hidden(client, name)
        revised, = [item for item in candidates(alice, connector_id)
                    if candidate_name(item) == "echo_owner" and item["activation_status"] == "disabled"]
        assert revised["contract"]["input_schema"]["properties"]["message"]["minLength"] == 1


@pytest.mark.asyncio
@pytest.mark.live_signed_identity
async def test_two_mcp_workers_share_one_renewal_and_each_execute_once(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    fixture = personal_provider
    second_url = os.environ["UMBOD_TEST_MCP_B_URL"]
    token = proxy_token(second_url, runtime_endpoints.bearer_token, fixture)
    async with expired_tool(runtime_endpoints, fixture) as (_, _, first, name), mcp_client(second_url, token) as second:
        exclusive = await find_tool(second, "exclusive_alice")
        before = checked(fixture.post("/control", json={"owner": "alice", "mode": "refresh_hold"}))
        async with asyncio.TaskGroup() as tasks:
            try:
                leader = tasks.create_task(owner_result(first, name, "alice"))
                async with asyncio.timeout(5):
                    while checked(fixture.get("/control"))["refreshes"] == before["refreshes"]:
                        await asyncio.sleep(0.05)
                waiter = tasks.create_task(owner_result(second, exclusive, "alice"))
                finished, _ = await asyncio.wait((leader, waiter), timeout=0.25)
                assert not finished
                assert_one_renewal(fixture, before, executions=0)
            finally:
                checked(fixture.post("/control", json={"owner": "alice", "mode": "normal"}))
        assert_one_renewal(fixture, before, executions=2)


@pytest.mark.asyncio
@pytest.mark.live_signed_identity
async def test_pre_dispatch_rejection_renews_and_continues_once(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    fixture = personal_provider
    async with shared_tool(runtime_endpoints, fixture) as (_, _, _, _, client, _, name):
        before = checked(fixture.post("/control", json={"owner": "alice", "mode": "reject_once"}))
        await owner_result(client, name, "alice")
        after = assert_one_renewal(fixture, before, executions=1)
        assert after["unauthorized"] == before["unauthorized"] + 1


@pytest.mark.asyncio
@pytest.mark.live_signed_identity
async def test_rejection_after_execution_reports_unknown_outcome_without_replay(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    fixture = personal_provider
    async with shared_tool(runtime_endpoints, fixture) as (_, _, _, _, client, _, name):
        before = checked(fixture.post("/control", json={"owner": "alice", "mode": "reject_after_execution"}))
        result = await client.call_tool(name, {"message": "same-arguments"}, raise_on_error=False)
        assert result.is_error is True
        assert result.structured_content is None
        message = " ".join(item.text for item in result.content if item.type == "text").lower()
        if "kind-personal-" in message or "invalid_token" in message:
            pytest.fail("Uncertain outcome disclosed downstream credentials or provider details")
        assert "unknown" in message
        assert "verify" in message or "inspect" in message
        assert "retry" in message
        after = checked(fixture.get("/control"))
        assert after["unauthorized"] == before["unauthorized"] + 1
        assert after["forwarded"] == before["forwarded"] + 1
        assert after["calls"] == before["calls"] + 1
        assert after["refreshes"] - before["refreshes"] in (0, 1)


@pytest.mark.parametrize("mode,status", (("refresh_denied", 409), ("refresh_uncertain", 503)))
@pytest.mark.live_signed_identity
def test_failed_refresh_requires_reconnect_without_provider_replay(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client, mode: str, status: int,
) -> None:
    fixture = personal_provider
    with personal_clients(runtime_endpoints, fixture) as (alice, _, connector_id, target):
        try:
            checked(fixture.post("/control", json={"owner": "alice", "mode": "normal"}))
            authorize(alice, fixture, connector_id, "alice")
            discover(alice, connector_id)
            enable_initial_tools(alice, target, connector_id)
            personal = f"/api/me/connectors/mcp/{connector_id}"
            health_url = personal + "/authorization"
            assert checked(alice.get(personal))["runtime_available"] is True
            before = checked(fixture.get("/control"))
            checked(fixture.post("/control", json={"owner": "alice", "mode": mode}))
            response = alice.post(health_url + "/refresh", json={})
            checked(response, status)
            assert response.headers["cache-control"] == "no-store"
            assert checked(alice.get(health_url)) == {"state": "reconnect_required", "reason": mode}
            assert checked(alice.get(personal))["runtime_available"] is False
            assert alice.post(health_url + "/refresh", json={}).status_code == 409
            after = checked(fixture.get("/control"))
            assert after["refreshes"] == before["refreshes"] + 1
            assert after["exchanges"] == before["exchanges"]
            assert after["calls"] == before["calls"]
            assert after["discoveries"] == before["discoveries"]
        finally:
            checked(fixture.post("/control", json={"owner": "alice", "mode": "normal"}))


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata_mode,method", [
    ("confidential_basic", "client_secret_basic"),
    ("confidential_post", "client_secret_post"),
])
@pytest.mark.live_signed_identity
async def test_dynamic_confidential_registration_is_shared_across_users_and_workers(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client, metadata_mode: str, method: str,
) -> None:
    fixture = personal_provider
    configuration = {"kind": "dynamic_confidential", "approved_issuers": [ISSUER], "token_endpoint_auth_method": method}
    with httpx2.Client(
        base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"],
        headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}, timeout=90,
    ) as alice_worker_b:
        initial = checked(fixture.post("/control", json={"owner": "metadata", "mode": metadata_mode}))
        try:
            with personal_clients(runtime_endpoints, fixture, configuration) as (alice, bob, connector_id, target):
                assert checked(fixture.get("/control")) == {**initial, "metadata_requests": initial["metadata_requests"] + 1}
                personal = f"/api/me/connectors/mcp/{connector_id}"
                policy = checked(alice.get(f"/api/admin/connectors/mcp/{connector_id}/personal-oauth"))
                assert policy["policy"]["client"] == configuration
                checked(fixture.post("/control", json={"owner": "alice", "mode": "short_lived"}))
                alice_client_id = authorize(alice_worker_b, fixture, connector_id, "alice", callback_client=alice)
                after_alice = checked(fixture.get("/control"))
                assert after_alice["registrations"] == initial["registrations"] + 1
                assert after_alice["exchanges"] == initial["exchanges"] + 1
                bob_client_id = authorize(bob, fixture, connector_id, "bob")
                assert bob_client_id == alice_client_id
                assert checked(fixture.get("/control"))["registrations"] == after_alice["registrations"]
                discover(bob, connector_id)
                alice_token = proxy_token(os.environ["UMBOD_TEST_MCP_B_URL"], runtime_endpoints.bearer_token, fixture)
                bob_token = proxy_token(runtime_endpoints.mcp_url, os.environ["UMBOD_TEST_BEARER_TOKEN_B"], fixture)
                await wait_for_expiry(alice, personal)
                checked(fixture.post("/control", json={"owner": "alice", "mode": "normal"}))
                before_refresh = checked(fixture.get("/control"))
                assert checked(alice_worker_b.post(personal + "/authorization/refresh", json={})) == {
                    "status": "refreshed", "discovery_required": True,
                }
                after_refresh = checked(fixture.get("/control"))
                assert after_refresh["refreshes"] == before_refresh["refreshes"] + 1
                assert after_refresh["registrations"] == after_alice["registrations"]
                assert after_refresh["exchanges"] == before_refresh["exchanges"]
                discover(alice, connector_id)
                enable_initial_tools(alice, target, connector_id)
                bob_selection = checked(bob.get(personal))
                async with mcp_client(os.environ["UMBOD_TEST_MCP_B_URL"], alice_token) as a, mcp_client(runtime_endpoints.mcp_url, bob_token) as b:
                    name = await find_tool(a, "echo_owner")
                    assert await find_tool(b, "echo_owner") == name
                    exclusive = await find_tool(a, "exclusive_alice")
                    assert not any(tool.name == exclusive for tool in await b.list_tools())
                    await owner_result(a, name, "alice")
                    await owner_result(b, name, "bob")
                    checked(alice_worker_b.delete(personal + "/authorization"), 204)
                    assert checked(alice.get(personal + "/authorization")) == {"state": "not_authorized"}
                    await denied(a, name, fixture)
                    assert checked(bob.get(personal)) == bob_selection
                    await owner_result(b, name, "bob")
                    assert checked(alice.get(personal))["enabled"] is False
                    assert checked(alice_worker_b.put(personal + "/enablement", json={"enabled": True}))["enabled"] is True
                    reconnected_client_id = authorize(alice_worker_b, fixture, connector_id, "alice", callback_client=alice)
                    assert reconnected_client_id == alice_client_id
                    discover(alice, connector_id)
                    await owner_result(a, name, "alice")
                final = checked(fixture.get("/control"))
                assert final["registrations"] == initial["registrations"] + 1
                assert final["exchanges"] == initial["exchanges"] + 3
                assert final["refreshes"] == initial["refreshes"] + 1
                for path in (personal, personal + "/authorization", f"/api/admin/connectors/mcp/{connector_id}/personal-oauth"):
                    response = alice.get(path)
                    checked(response)
                    assert "kind-personal-dcr-secret-" not in response.text
        finally:
            checked(fixture.post("/control", json={"owner": "alice", "mode": "normal"}))
            checked(fixture.post("/control", json={"owner": "metadata", "mode": "normal"}))


@pytest.mark.asyncio
@pytest.mark.live_signed_identity
async def test_personal_oauth_execution_is_owner_bound_and_rechecks_live_policy(
    runtime_endpoints: RuntimeEndpoints, personal_provider: httpx2.Client,
) -> None:
    unauthorized_connectors = await asyncio.to_thread(
        httpx2.get, runtime_endpoints.api_base_url + "/api/me/connectors/mcp",
    )
    assert unauthorized_connectors.status_code == 401
    fixture = personal_provider
    with personal_clients(runtime_endpoints, fixture) as (alice, bob, connector_id, target):
        initial_counters = checked(fixture.get("/control"))
        health_url = f"/api/me/connectors/mcp/{connector_id}/authorization"
        assert checked(alice.get(health_url)) == {"state": "not_authorized"}
        authorize(alice, fixture, connector_id, "alice")
        assert checked(alice.get(health_url))["state"] == "authorized"
        alice_mcp_token = proxy_token(runtime_endpoints.mcp_url, runtime_endpoints.bearer_token, fixture)
        bob_mcp_token = proxy_token(os.environ["UMBOD_TEST_MCP_B_URL"], os.environ["UMBOD_TEST_BEARER_TOKEN_B"], fixture)
        async with mcp_client(runtime_endpoints.mcp_url, alice_mcp_token) as a, mcp_client(os.environ["UMBOD_TEST_MCP_B_URL"], bob_mcp_token) as b:
            assert not any(tool.name.endswith("echo_owner") for tool in await a.list_tools())
            assert candidates(alice, connector_id) == []
            assert checked(alice.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is False
            assert checked(bob.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is False
            discover(alice, connector_id)
            initial = candidates(bob, connector_id)
            assert sorted(map(candidate_name, initial)) == sorted(INITIAL_TOOLS)
            assert all(item["available"] and item["activation_status"] == "disabled" for item in initial)
            await assert_private_inventory(a, "alice", ())
            activate(bob, connector_id, "enabled", *INITIAL_TOOLS)
            await assert_private_inventory(a, "alice", ())
            grant_tools(bob, target, connector_id, "enabled", *INITIAL_TOOLS)
            assert checked(alice.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is True
            assert checked(bob.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is False
            name = await find_tool(a, "echo_owner")
            exclusive = await find_tool(a, "exclusive_alice")
            assert not any(tool.name.endswith("echo_owner") for tool in await b.list_tools())
            await denied(b, name, fixture)
            authorize(bob, fixture, connector_id, "bob")
            assert checked(bob.get(health_url))["state"] == "authorized"
            assert checked(fixture.get("/control"))["exchanges"] == initial_counters["exchanges"] + 2
            discover(bob, connector_id)
            assert checked(bob.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is True
            assert await find_tool(b, "echo_owner") == name
            await owner_result(a, name, "alice")
            await owner_result(b, name, "bob")
            await assert_private_inventory(a, "alice", ("echo_owner", "exclusive_alice"))
            await assert_private_inventory(b, "bob", ("echo_owner",))
            shared = candidates(alice, connector_id)
            assert sorted(map(candidate_name, shared)) == sorted(INITIAL_TOOLS)
            assert all(item["activation_status"] == "enabled" for item in shared)
            await assert_live_revocation(alice, target, fixture, connector_id, a, b)
            refresh_url = health_url + "/refresh"
            before_refresh = checked(fixture.get("/control"))
            assert checked(alice.get(health_url))["refresh_supported"] is True
            checked(fixture.post("/control", json={"owner": "alice", "mode": "refresh_hold"}))
            pending_refresh = asyncio.create_task(asyncio.to_thread(alice.post, refresh_url, json={}))
            try:
                with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}, timeout=30) as second_worker:
                    for _ in range(50):
                        if checked(second_worker.get(health_url))["state"] == "refreshing":
                            break
                        await asyncio.sleep(0.1)
                    else:
                        raise AssertionError("Second REST worker did not observe durable refresh claim")
                    conflicting = second_worker.post(refresh_url, json={})
                    assert conflicting.status_code == 409
                    assert conflicting.json() == {"detail": {"code": "personal_refresh_conflict"}}
                    assert second_worker.post(f"/api/me/connectors/mcp/{connector_id}/oauth/attempts", json={}).status_code == 409
                    assert checked(second_worker.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is False
                    waiting_call = asyncio.create_task(owner_result(a, name, "alice"))
                    finished, _ = await asyncio.wait((waiting_call,), timeout=0.25)
                    assert not finished
                    assert checked(bob.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is True
            finally:
                checked(fixture.post("/control", json={"owner": "alice", "mode": "normal"}))
            refreshed = await pending_refresh
            await waiting_call
            assert refreshed.headers["cache-control"] == "no-store"
            assert checked(refreshed) == {"status": "refreshed", "discovery_required": True}
            after_refresh = checked(fixture.get("/control"))
            assert after_refresh["refreshes"] == before_refresh["refreshes"] + 1
            assert after_refresh["exchanges"] == before_refresh["exchanges"]
            assert after_refresh["discoveries"] > before_refresh["discoveries"]
            assert after_refresh["calls"] == before_refresh["calls"] + 1
            assert checked(alice.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is True
            await owner_result(a, name, "alice")
            await owner_result(a, exclusive, "alice")
            assert not any(tool.name == exclusive for tool in await b.list_tools())
            await denied(b, exclusive, fixture)
            await assert_private_inventory(a, "alice", INITIAL_TOOLS)
            bob_before_disable = checked(bob.get(f"/api/me/connectors/mcp/{connector_id}"))
            assert bob_before_disable["enabled"] is True
            assert bob_before_disable["runtime_available"] is True
            checked(alice.put(f"/api/me/connectors/mcp/{connector_id}/enablement", json={"enabled": False}))
            await denied(a, name, fixture)
            await wait_until_tool_hidden(a, name)
            await owner_result(b, name, "bob")
            assert checked(bob.get(f"/api/me/connectors/mcp/{connector_id}")) == bob_before_disable
            checked(alice.put(f"/api/me/connectors/mcp/{connector_id}/enablement", json={"enabled": True}))
            checked(alice.delete(f"/api/me/connectors/mcp/{connector_id}/authorization"), 204)
            assert checked(alice.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is False
            assert checked(bob.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is True
            await denied(a, name, fixture)
            await owner_result(b, name, "bob")
            before_forbidden = checked(fixture.post("/control", json={"owner": "bob", "mode": "forbidden"}))
            await denied(b, name, fixture)
            assert checked(fixture.get("/control"))["token_requests"] == before_forbidden["token_requests"]
            assert checked(bob.get(health_url))["state"] == "authorized"
            checked(fixture.post("/control", json={"owner": "bob", "mode": "normal"}))
            await owner_result(b, name, "bob")
            before = checked(fixture.get("/control"))
            checked(fixture.post("/control", json={"owner": "bob", "mode": "unauthorized"}))
            result = await b.call_tool(name, {"message": "same-arguments"}, raise_on_error=False)
            assert result.is_error is True
            assert result.structured_content is None
            message = " ".join(item.text for item in result.content if item.type == "text")
            assert "Sign in again" in message
            assert_recovery_link(message, connector_id)
            after = assert_one_renewal(fixture, before, executions=0)
            assert after["unauthorized"] == before["unauthorized"] + 2
            rejected_health = bob.get(health_url)
            assert rejected_health.headers["cache-control"] == "no-store"
            assert checked(rejected_health) == {"state": "reconnect_required", "reason": "provider_rejected"}
            assert checked(bob.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is False
            assert checked(alice.get(health_url)) == {"state": "not_authorized"}
            checked(fixture.post("/control", json={"owner": "bob", "mode": "normal"}))
            await recovery_required(b, name, fixture, connector_id, "Sign in again")
            authorize(bob, fixture, connector_id, "bob")
            assert checked(bob.get(health_url))["state"] == "authorized"
            assert checked(bob.get(f"/api/me/connectors/mcp/{connector_id}"))["runtime_available"] is False
            await recovery_required(b, name, fixture, connector_id, "load tools")
            discover(bob, connector_id)
            await owner_result(b, name, "bob")
            policy_url = f"/api/admin/connectors/mcp/{connector_id}/personal-oauth"
            policy = checked(alice.get(policy_url))["policy"]
            settings = {"requested_scopes": [], "client": {"kind": "preconfigured_public", "issuer_url": ISSUER, "client_id": "kind-personal-client"}}
            rotated = checked(alice.put(policy_url, json={"expected_revision": policy["revision"], "settings": settings}))
            await denied(b, name, fixture)
            await wait_until_tool_hidden(b, name)
            settings["requested_scopes"] = ["read"]
            restored = checked(alice.put(policy_url, json={"expected_revision": rotated["policy"]["revision"], "settings": settings}))
            assert_validated_setup(restored)
            checked(alice.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish"))
            authorize(bob, fixture, connector_id, "bob")
            discover(bob, connector_id)
            assert await find_tool(b, "echo_owner") == name
            await owner_result(b, name, "bob")
            checked(alice.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/unpublish"))
            await denied(b, name, fixture)
            await wait_until_tool_hidden(b, name)
            checked(alice.post(f"/api/admin/connectors/downstream_mcp/{connector_id}/publish"))
            assert await find_tool(b, "echo_owner") == name
            await owner_result(b, name, "bob")
        for token in (None, "invalid-user"):
            headers = {} if token is None else {"Authorization": "Bearer " + token}
            response = await asyncio.to_thread(
                httpx2.post, runtime_endpoints.mcp_url, headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            assert response.status_code == 401
