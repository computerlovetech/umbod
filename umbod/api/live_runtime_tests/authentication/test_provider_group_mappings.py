import os
import ssl
from contextlib import AsyncExitStack, ExitStack
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from fastmcp import Client

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.filesystem.contracts import FILESYSTEM, checked_summary, tool_payload, wait_for_filesystem_tools
from live_runtime_tests.support.filesystem.homes import NAMESPACE_ADMIN, caller_namespaces
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token

pytestmark = pytest.mark.live_unmapped_identity

GROUPS = "/api/admin/groups"
MAPPINGS = "/api/admin/system-settings/provider-group-mappings"
DIRECT_GROUP = "members"
ADMIN_GROUP = "admin"


def caller_api(resources: ExitStack, url: str, bearer: str) -> httpx2.Client:
    return resources.enter_context(httpx2.Client(
        base_url=url, headers={"Authorization": "Bearer " + bearer}, timeout=30,
    ))


def delete_group(admin: httpx2.Client, group_id: str) -> None:
    checked(admin.request("DELETE", GROUPS, json={"group_id": group_id}), 204)


def delete_namespace(admin: httpx2.Client, namespace: dict[str, Any]) -> None:
    checked(admin.request("DELETE", f"{NAMESPACE_ADMIN}/{namespace['id']}", json={
        "expected_revision": namespace["revision"], "expected_root_revision": namespace["root_revision"],
    }), 204)


def prepare_membership_namespaces(
    resources: ExitStack, admin: httpx2.Client, test_id: str, group_ids: tuple[str, ...],
) -> dict[str, str]:
    registered = {group["group_id"] for group in checked(admin.get(GROUPS))["groups"]}
    roots: dict[str, str] = {}
    for group_id in group_ids:
        if group_id not in registered:
            checked(admin.post(GROUPS, json={"group_id": group_id}), 204)
            resources.callback(delete_group, admin, group_id)
        namespace = checked(admin.post(NAMESPACE_ADMIN, json={
            "name": f"provider-{test_id}-{group_id}", "groups": [{"group_id": group_id, "access": "read"}],
        }), 201)
        resources.callback(delete_namespace, admin, namespace)
        roots[group_id] = namespace["root_node_id"]
    return roots


async def assert_membership_access(
    rest: httpx2.Client, mcp: Client[Any], allowed_roots: set[str], denied_roots: set[str],
) -> None:
    rest_namespaces = caller_namespaces(rest)
    browse = tool_payload(await mcp.call_tool("filesystem_browse", {"operation": "namespaces"}))
    assert browse["result"]["namespaces"] == rest_namespaces
    visible_roots = {namespace["root_node_id"] for namespace in rest_namespaces}
    assert allowed_roots <= visible_roots
    assert denied_roots.isdisjoint(visible_roots)

    for root in allowed_roots:
        allowed = checked_summary(rest.get(f"{FILESYSTEM}/nodes/{root}"), 200)
        assert allowed["id"] == root
        assert allowed["permissions"]["can_read"] is True
        inspected = tool_payload(await mcp.call_tool("filesystem_browse", {
            "operation": "stat", "target": {"type": "node", "node_id": root},
        }))["result"]["node"]
        assert inspected["id"] == root
        assert inspected["permissions"] == allowed["permissions"]

    for root in denied_roots:
        assert rest.get(f"{FILESYSTEM}/nodes/{root}").status_code == 403
        denied = await mcp.call_tool("filesystem_browse", {
            "operation": "stat", "target": {"type": "node", "node_id": root},
        }, raise_on_error=False)
        assert denied.is_error
        assert "filesystem_permission_denied" in denied.content[0].text


def mapping(external_value: str, group_id: str) -> dict[str, str]:
    return {"external_value": external_value, "group_id": group_id}


def set_overrides(
    writer: httpx2.Client, reader: httpx2.Client, mappings: list[dict[str, str]],
) -> None:
    saved = checked(writer.patch(MAPPINGS, json={"operation": "set", "mappings": mappings}))
    assert saved == {"source": "admin_override", "mappings": mappings}
    assert checked(reader.get(MAPPINGS)) == saved


@pytest.mark.asyncio
async def test_provider_group_overrides_change_live_access_across_api_and_mcp_workers(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    member_bearer = os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN")
    if not member_bearer:
        pytest.skip("Requires the runner's signed personal-runtime phase")
    api_urls = (runtime_endpoints.api_base_url, os.environ["UMBOD_TEST_API_B_BASE_URL"])
    mcp_urls = (runtime_endpoints.mcp_url, os.environ["UMBOD_TEST_MCP_B_URL"])
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    test_id = uuid4().hex[:12]
    mapped_group = f"mapped-{test_id}"
    admin_bearer = runtime_endpoints.bearer_token
    async with AsyncExitStack() as mcp:
        http = mcp.enter_context(ExitStack())
        primary_admin, secondary_admin = (caller_api(http, url, admin_bearer) for url in api_urls)
        member_apis = [caller_api(http, url, member_bearer) for url in api_urls]
        identity = http.enter_context(httpx2.Client(
            base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30,
        ))
        roots = prepare_membership_namespaces(http, primary_admin, test_id, (DIRECT_GROUP, mapped_group, ADMIN_GROUP))
        direct_root, mapped_root, admin_root = (roots[group] for group in (DIRECT_GROUP, mapped_group, ADMIN_GROUP))
        original = checked(secondary_admin.get(MAPPINGS))
        assert original == {"source": "built_in_default", "mappings": []}
        assert checked(primary_admin.get(MAPPINGS)) == original

        member_mcps = [await mcp.enter_async_context(
            mcp_client(url, proxy_token(url, member_bearer, identity)),
        ) for url in mcp_urls]
        public_admin = await mcp.enter_async_context(
            mcp_client(mcp_urls[0], proxy_token(mcp_urls[0], admin_bearer, identity)),
        )
        admin_url = runtime_endpoints.admin_mcp_url
        administrator = await mcp.enter_async_context(
            mcp_client(admin_url, proxy_token(admin_url, admin_bearer, identity)),
        )
        for client in (*member_mcps, public_admin):
            await wait_for_filesystem_tools(client, {"filesystem_browse"})
        member_workers = tuple(zip(member_apis, member_mcps, strict=True))
        all_roots = set(roots.values())
        administrator_discovery = {"request": {"operation": "list_connectors"}}
        assert not (await administrator.call_tool("admin_discover", administrator_discovery)).is_error
        denied_edit = member_apis[0].patch(
            MAPPINGS, json={"operation": "set", "mappings": [mapping(DIRECT_GROUP, DIRECT_GROUP)]},
        )
        assert denied_edit.status_code == 403
        for rest, public_mcp in (*member_workers, (primary_admin, public_admin)):
            await assert_membership_access(rest, public_mcp, set(), all_roots)

        try:
            set_overrides(primary_admin, secondary_admin, [mapping(DIRECT_GROUP, mapped_group)])
            for rest, public_mcp in member_workers:
                await assert_membership_access(rest, public_mcp, {mapped_root}, {direct_root, admin_root})
            await assert_membership_access(primary_admin, public_admin, set(), all_roots)

            set_overrides(secondary_admin, primary_admin, [mapping(ADMIN_GROUP, ADMIN_GROUP)])
            for rest, public_mcp in member_workers:
                await assert_membership_access(rest, public_mcp, set(), all_roots)
            await assert_membership_access(primary_admin, public_admin, {admin_root}, {direct_root, mapped_root})
        finally:
            restored = checked(secondary_admin.patch(MAPPINGS, json={"operation": "reset"}))
        assert restored == original == checked(primary_admin.get(MAPPINGS))
        for rest, public_mcp in (*member_workers, (primary_admin, public_admin)):
            await assert_membership_access(rest, public_mcp, set(), all_roots)
        assert not (await administrator.call_tool("admin_discover", administrator_discovery)).is_error


@pytest.mark.asyncio
async def test_public_mcp_oauth_applies_only_the_explicitly_selected_groups(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    member_bearer = os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN")
    if not member_bearer:
        pytest.skip("Requires the runner's signed personal-runtime phase")
    test_id = uuid4().hex[:12]
    selected_groups = (f"observability-{test_id}", f"adr-author-{test_id}")
    group_ids = (*selected_groups, f"unselected-{test_id}")
    tls = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    url = runtime_endpoints.mcp_url
    with ExitStack() as resources:
        admin = caller_api(resources, runtime_endpoints.api_base_url, runtime_endpoints.bearer_token)
        member = caller_api(resources, runtime_endpoints.api_base_url, member_bearer)
        identity = resources.enter_context(httpx2.Client(
            base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=tls, timeout=30,
        ))
        roots = prepare_membership_namespaces(resources, admin, test_id, group_ids)
        assert checked(admin.get(MAPPINGS)) == {"source": "built_in_default", "mappings": []}
        try:
            set_overrides(admin, admin, [mapping(DIRECT_GROUP, group_id) for group_id in group_ids])
            assert set(roots.values()) <= {namespace["root_node_id"] for namespace in caller_namespaces(member)}

            token = proxy_token(url, member_bearer, identity, selected_groups=selected_groups)
            async with mcp_client(url, token) as client:
                await wait_for_filesystem_tools(client, {"filesystem_browse"})
                namespaces = tool_payload(await client.call_tool("filesystem_browse", {"operation": "namespaces"}))
                visible_roots = {namespace["root_node_id"] for namespace in namespaces["result"]["namespaces"]}
                assert visible_roots.intersection(roots.values()) == {roots[group_id] for group_id in selected_groups}
        finally:
            checked(admin.patch(MAPPINGS, json={"operation": "reset"}))
