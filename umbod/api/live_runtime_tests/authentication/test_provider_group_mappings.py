import asyncio
import os
import ssl
from contextlib import AsyncExitStack, ExitStack
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from fastmcp import Client

from live_runtime_tests.support.deletion import assert_browser_receipt, delete_group, delete_namespace, prepare_mapping_reset
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.group_target import GroupTarget
from live_runtime_tests.support.filesystem.contracts import FILESYSTEM, checked_summary, tool_payload, wait_for_filesystem_tools
from live_runtime_tests.support.filesystem.homes import NAMESPACE_ADMIN, caller_namespaces
from live_runtime_tests.support.mcp import checked, mcp_client, proxy_token
from live_runtime_tests.support.provider_group_mappings import MAPPINGS, restore_mappings
from live_runtime_tests.support.user_grants import observed_user_id

pytestmark = pytest.mark.live_unmapped_identity

GROUPS = "/api/admin/groups"
CONFLICT = "provider_group_mappings_revision_conflict"
DIRECT_GROUP = "members"
ADMIN_GROUP = "admin"


def caller_api(resources: ExitStack, url: str, bearer: str) -> httpx2.Client:
    return resources.enter_context(httpx2.Client(
        base_url=url, headers={"Authorization": "Bearer " + bearer}, timeout=30,
    ))


def prepare_membership_namespaces(
    resources: ExitStack, admin: httpx2.Client, test_id: str, group_ids: tuple[str, ...],
) -> dict[str, str]:
    registered = {group["group_id"] for group in checked(admin.get(GROUPS))["groups"]}
    roots: dict[str, str] = {}
    for group_id in group_ids:
        if group_id not in registered:
            checked(admin.post(GROUPS, json={"group_id": group_id}), 204)
            resources.callback(delete_group, admin, group_id)
    catalogue = admin.get(GROUPS)
    for group_id in group_ids:
        target = GroupTarget.select(catalogue, group_id)
        namespace = checked(admin.post(NAMESPACE_ADMIN, json={"name": f"provider-{test_id}-{group_id}"}), 201)
        resources.callback(delete_namespace, admin, namespace["id"])
        target.set_namespace_access(admin, namespace, "read")
        roots[group_id] = namespace["root_node_id"]
    return roots


async def prepare_user_namespace(
    resources: ExitStack, admin: httpx2.Client, member: httpx2.Client, test_id: str,
) -> str:
    user_id = await observed_user_id(admin, member, "Kind Member")
    namespace = checked(admin.post(NAMESPACE_ADMIN, json={"name": f"user-{test_id}"}), 201)
    resources.callback(delete_namespace, admin, namespace["id"])
    path = f"/api/admin/permissions/targets/user/{user_id}/filesystem-grants"
    state = checked(admin.get(path))
    assert all(row["direct"] == "none" for row in state["namespaces"])
    saved = checked(admin.put(path, json={
        "expected_etag": state["etag"], "enabled": True, "node_shares_enabled": True,
        "direct": [{"namespace_id": namespace["id"], "access": "read"}],
    }))
    resources.callback(lambda: checked(admin.put(path, json={
        "expected_etag": saved["etag"], "enabled": True, "node_shares_enabled": True, "direct": [],
    })))
    return namespace["root_node_id"]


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
        await assert_stat_denied(mcp, root)


async def assert_stat_denied(mcp: Client[Any], root: str) -> None:
    denied = await mcp.call_tool("filesystem_browse", {
        "operation": "stat", "target": {"type": "node", "node_id": root},
    }, raise_on_error=False)
    assert denied.is_error
    assert "filesystem_permission_denied" in denied.content[0].text


def mapping(external_value: str, group_id: str) -> dict[str, str]:
    return {"external_value": external_value, "group_id": group_id}


async def admin_result(admin: Client[Any], tool: str, operation: str, **fields: Any) -> dict[str, Any]:
    response = await admin.call_tool(tool, {"request": {"operation": operation, **fields}})
    assert response.structured_content is not None
    envelope = response.structured_content["result"]
    assert envelope["operation"] == operation
    return envelope["result"]


async def assert_observed_member(member: httpx2.Client, rest: httpx2.Client, admin: Client[Any]) -> None:
    checked(member.post("/api/me/identity-observations"), 204)
    search = {"query": DIRECT_GROUP.upper(), "limit": 1}
    async with asyncio.timeout(15):
        while True:
            observed = checked(rest.get("/api/admin/identity-directory/groups", params=search))
            if observed["groups"]:
                break
            await asyncio.sleep(0.1)
    assert [group["value"] for group in observed["groups"]] == [DIRECT_GROUP]
    assert await admin_result(admin, "admin_discover", "search_observed_groups", **search) == observed


async def assert_stale_mcp_edit(
    admin: Client[Any], stale_revision: str, current: dict[str, Any],
) -> None:
    rejected = await admin.call_tool("admin_apply", {"request": {
        "operation": "update_provider_group_mappings",
        "change": {"operation": "set", "expected_revision": stale_revision, "mappings": []},
    }}, raise_on_error=False)
    assert rejected.is_error
    assert rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == CONFLICT
    assert await admin_result(admin, "admin_inspect", "read_provider_group_mappings") == current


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
        assert original["source"] == "built_in_default"
        assert original["mappings"] == []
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
            MAPPINGS, json={"operation": "set", "expected_revision": original["revision"],
                            "mappings": [mapping(DIRECT_GROUP, DIRECT_GROUP)]},
        )
        assert denied_edit.status_code == 403
        for rest, public_mcp in (*member_workers, (primary_admin, public_admin)):
            await assert_membership_access(rest, public_mcp, set(), all_roots)

        await assert_observed_member(member_apis[0], primary_admin, administrator)
        member_pair = mapping(DIRECT_GROUP, mapped_group)
        granted = await admin_result(administrator, "admin_apply", "update_provider_group_mappings", change={
            "operation": "edit", "expected_revision": original["revision"], "add": [member_pair],
        })
        latest = granted["revision"]
        try:
            assert latest != original["revision"]
            assert granted == {"source": "admin_override", "mappings": [member_pair], "revision": latest}
            assert checked(primary_admin.get(MAPPINGS)) == granted
            stale = checked(prepare_mapping_reset(secondary_admin, original["revision"]), 409)
            assert stale["detail"]["code"] == CONFLICT
            assert checked(secondary_admin.get(MAPPINGS)) == granted
            for rest, public_mcp in member_workers:
                await assert_membership_access(rest, public_mcp, {mapped_root}, {direct_root, admin_root})
            await assert_membership_access(primary_admin, public_admin, set(), all_roots)

            assert member_apis[0].get(MAPPINGS).status_code == 403
            admin_pair = mapping(ADMIN_GROUP, ADMIN_GROUP)
            revoked = checked(secondary_admin.patch(MAPPINGS, json={
                "operation": "edit", "expected_revision": latest, "remove": [member_pair], "add": [admin_pair],
            }))
            latest = revoked["revision"]
            assert revoked["mappings"] == [admin_pair]
            assert checked(primary_admin.get(MAPPINGS)) == revoked
            assert await admin_result(administrator, "admin_inspect", "read_provider_group_mappings") == revoked
            await assert_stale_mcp_edit(administrator, granted["revision"], revoked)
            for rest, public_mcp in member_workers:
                await assert_membership_access(rest, public_mcp, set(), all_roots)
            await assert_membership_access(primary_admin, public_admin, {admin_root}, {direct_root, mapped_root})
            await assert_browser_receipt(administrator, {
                "operation": "update_provider_group_mappings",
                "reset": {"operation": "reset", "expected_revision": latest},
            }, "reset_provider_group_mappings", revoked, original)
            assert checked(secondary_admin.get(MAPPINGS)) == original
        finally:
            if checked(secondary_admin.get(MAPPINGS))["revision"] == latest:
                restore_mappings(secondary_admin, original, latest)
        assert original == checked(primary_admin.get(MAPPINGS))
        assert await admin_result(administrator, "admin_inspect", "read_provider_group_mappings") == original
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
        original = checked(admin.get(MAPPINGS))
        assert original["source"] == "built_in_default"
        mappings = [mapping(DIRECT_GROUP, group_id) for group_id in group_ids]
        saved = checked(admin.patch(MAPPINGS, json={
            "operation": "set", "expected_revision": original["revision"], "mappings": mappings,
        }))
        resources.callback(restore_mappings, admin, original, saved["revision"])
        assert saved["mappings"] == mappings
        assert checked(admin.get(MAPPINGS)) == saved
        user_root = await prepare_user_namespace(resources, admin, member, test_id)
        assert {*roots.values(), user_root} <= {namespace["root_node_id"] for namespace in caller_namespaces(member)}
        assert checked_summary(member.get(f"{FILESYSTEM}/nodes/{user_root}"), 200)["permissions"]["can_read"] is True

        token = proxy_token(url, member_bearer, identity, selected_groups=selected_groups)
        async with mcp_client(url, token) as client:
            await wait_for_filesystem_tools(client, {"filesystem_browse"})
            namespaces = tool_payload(await client.call_tool("filesystem_browse", {"operation": "namespaces"}))
            visible_roots = {namespace["root_node_id"] for namespace in namespaces["result"]["namespaces"]}
            assert visible_roots.intersection(roots.values()) == {roots[group_id] for group_id in selected_groups}
            assert user_root not in visible_roots
            await assert_stat_denied(client, user_root)
