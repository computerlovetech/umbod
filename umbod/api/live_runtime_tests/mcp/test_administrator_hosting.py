import os
import ssl
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from jsonschema import Draft202012Validator

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.mcp import mcp_client, proxy_token

pytestmark = pytest.mark.live_signed_identity

CONNECTOR = {"connector_kind": "native", "connector_id": "test"}
ADMINISTRATOR_REQUESTS = {
    "admin_discover": {"operation": "list_connectors"},
    "admin_inspect": {"operation": "read_connector_configuration", "connector": CONNECTOR},
    "admin_apply": {
        "operation": "update_connector_configuration",
        "connector": CONNECTOR,
        "desired_state": {},
    },
}


@pytest.mark.asyncio
async def test_native_setup_handoff_preserves_browser_corrections(runtime_endpoints: RuntimeEndpoints) -> None:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the verified-user runtime stage")
    url = runtime_endpoints.admin_mcp_url
    context = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=context, timeout=30) as identity:
        token = proxy_token(url, runtime_endpoints.bearer_token, identity)
        async with mcp_client(url, token) as author:
            inspection = await author.call_tool("admin_inspect", {"request": {
                "operation": "read_connector_configuration", "connector": CONNECTOR,
            }})
            assert inspection.structured_content is not None
            snapshot = inspection.structured_content["result"]["result"]["setup"]
            assert snapshot["configuration_saved"]
            assert snapshot["fields"] == [{"name": "instance_name", "type": "string", "required": True, "secret": False}]
            key = str(uuid4())
            prepared = await author.call_tool("admin_apply", {"request": {
                "operation": "update_connector_configuration",
                "proposal": {
                    "operation": "configure", "connector": CONNECTOR, "expected_revision": snapshot["revision"],
                    "configuration": {"settings": {"instance_name": "Suggested"}}, "idempotency_key": key,
                },
            }})
            assert prepared.structured_content is not None
            proposal = prepared.structured_content["result"]["result"]
            setup_id = proposal["setup_id"]
            origin = proposal["review_url"].removesuffix(f"/setup/native/{setup_id}")
            headers = {
                "Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}', "Origin": origin,
                "X-Umbod-Web-Request": "1", "Sec-Fetch-Site": "same-origin",
            }
            path = f"/api/admin/connector-proposals/{setup_id}"
            with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as browser:
                review = browser.get(path).raise_for_status().json()
                assert review["settings"] == {"instance_name": "Suggested"}
                configuration_url = "/api/admin/connectors/native/test/configuration"
                previous = browser.get(configuration_url).raise_for_status().json()
                rejected = browser.post(f"{path}/approve", json={"settings": {"instance_name": ""}})
                assert rejected.status_code == 422
                assert browser.get(configuration_url).raise_for_status().json() == previous
                assert browser.get(path).raise_for_status().json() == review
                corrected = {"instance_name": f"Kind-{setup_id}"}
                approved = browser.post(f"{path}/approve", json={"settings": corrected})
                assert approved.raise_for_status().json() == {"status": "ready", "connector_id": "test"}
                saved = browser.get(configuration_url).raise_for_status().json()
                assert saved["values"] == corrected
                assert saved["revision"] != previous["revision"]
            status = await author.call_tool("admin_inspect", {"request": {
                "operation": "recover_setup", "idempotency_key": key,
            }})
            assert status.structured_content is not None
            assert status.structured_content["result"]["result"]["status"] == "ready"
            inspected = await author.call_tool("admin_inspect", {"request": ADMINISTRATOR_REQUESTS["admin_inspect"]})
            assert inspected.structured_content is not None
            state = inspected.structured_content["result"]["result"]
            assert state["can_publish"] is True and state["diagnostic"] == "ready"


@pytest.mark.asyncio
async def test_another_administrator_can_review_and_register_downstream_setup(runtime_endpoints: RuntimeEndpoints) -> None:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the verified-user runtime stage")
    url = runtime_endpoints.admin_mcp_url
    context = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=context, timeout=30) as identity:
        token = proxy_token(url, runtime_endpoints.bearer_token, identity)
        async with mcp_client(url, token) as author:
            metadata = {
                "display_name": "Review test", "capability_description": "Review handoff",
                "tool_name_prefix": "reviewtest", "public_path": f"/mcp/proxies/review-{uuid4().hex}",
            }
            endpoint = "https://review.example/mcp"
            prepared = await author.call_tool("admin_apply", {"request": {
                "operation": "prepare_connector_setup",
                "proposal": {
                    "operation": "create", "connector": {"connector_kind": "downstream_mcp"},
                    "configuration": {
                        "endpoint_url": endpoint, **metadata, "authentication": {"auth_type": "oauth", "authorization_mode": "personal"},
                    }, "idempotency_key": str(uuid4()),
                },
            }})
            assert prepared.structured_content is not None
            assert prepared.structured_content["result"]["operation"] == "prepare_connector_setup"
            proposal = prepared.structured_content["result"]["result"]
            setup_id = proposal["setup_id"]
            origin = proposal["review_url"].removesuffix(f"/setup/mcp/{setup_id}")
            headers = {
                "Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}', "Origin": origin,
                "X-Umbod-Web-Request": "1", "Sec-Fetch-Site": "same-origin",
            }
            path = "/api/admin/connectors/mcp"
            with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as browser:
                review = browser.get(f"/api/admin/connector-proposals/{setup_id}").raise_for_status().json()
                assert review["endpoint_url"] == endpoint
                assert review["authentication"] == {"auth_type": "oauth", "authorization_mode": "personal"}
                created = browser.post(f"{path}/personal-oauth", headers={"X-Umbod-Setup-Id": setup_id}, json={
                    "metadata": metadata, "configuration": {"endpoint_url": endpoint},
                }).raise_for_status().json()
                connector_id = created["connector"]["connector_id"]
                try:
                    assert created["connector"]["publication_status"] == "unpublished"
                    assert created["setup"]["state"]["status"] == "failed"
                    status = await author.call_tool("admin_inspect", {"request": {
                        "operation": "read_setup", "setup_id": setup_id,
                    }})
                    assert status.structured_content is not None
                    assert status.structured_content["result"]["result"]["status"] == "registered"
                    assert status.structured_content["result"]["result"]["connector_id"] == connector_id
                    inspected = await author.call_tool("admin_inspect", {"request": {
                        "operation": "read_connector_configuration",
                        "connector": {"connector_kind": "downstream_mcp", "connector_id": connector_id},
                    }})
                    assert inspected.structured_content is not None
                    state = inspected.structured_content["result"]["result"]
                    assert state["publication_state"] == "unpublished"
                    assert state["can_publish"] is False and state["diagnostic"] == "oauth_setup_required"
                    auth = await author.call_tool("admin_inspect", {"request": {
                        "operation": "read_connector_authentication_status", "connector": state["connector"],
                    }})
                    assert auth.structured_content is not None
                    assert auth.structured_content["result"]["result"]["status"] == "setup_required"
                    refresh = await author.call_tool("admin_apply", {"request": {
                        "operation": "refresh_connector_discovery", "connector": state["connector"],
                    }}, raise_on_error=False)
                    assert refresh.is_error and endpoint not in repr(refresh)
                finally:
                    browser.delete(f"{path}/{connector_id}").raise_for_status()


@pytest.mark.asyncio
async def test_connector_deletion_without_elicitation_leaves_inventory_unchanged(
    runtime_endpoints: RuntimeEndpoints,
) -> None:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the verified-user runtime stage")
    url = runtime_endpoints.admin_mcp_url
    context = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=context, timeout=30) as identity:
        token = proxy_token(url, runtime_endpoints.bearer_token, identity)
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    path = "/api/admin/connectors/mcp"
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=30) as rest:
        created = rest.post(f"{path}/personal-oauth", json={
            "metadata": {
                "display_name": "Deletion test", "capability_description": "Deletion without approval",
                "public_path": f"/mcp/proxies/deletion-{uuid4().hex}",
            },
            "configuration": {"endpoint_url": "https://deletion.invalid/mcp"},
        }).raise_for_status().json()
        connector_id = created["connector"]["connector_id"]
        try:
            async with mcp_client(url, token) as admin:
                inventory = {"request": ADMINISTRATOR_REQUESTS["admin_discover"]}
                before = await admin.call_tool("admin_discover", inventory)
                assert before.structured_content is not None
                connector = {"connector_kind": "downstream_mcp", "connector_id": connector_id}
                assert connector in [entry["connector"] for entry in before.structured_content["result"]["result"]]
                response = await admin.session.call_tool("admin_apply", {"request": {
                    "operation": "delete_connector", "connector": connector,
                }}, allow_input_required=True, read_timeout_seconds=30)
                assert response.result_type == "complete"
                assert response.is_error
                guidance = response.meta["computerlove.tech/umbod"]["guidance"]
                assert guidance["error"]["code"] == "connector_deletion_approval_unavailable"
                assert guidance["operation_state"] == "not_started"
                after = await admin.call_tool("admin_discover", inventory)
                assert after.structured_content == before.structured_content
        finally:
            rest.delete(f"{path}/{connector_id}").raise_for_status()


@pytest.mark.asyncio
async def test_mcp_namespace_grant_uses_same_registration_and_policy_as_rest(runtime_endpoints: RuntimeEndpoints) -> None:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the verified-user runtime stage")
    url = runtime_endpoints.admin_mcp_url
    context = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=context, timeout=30) as identity:
        token = proxy_token(url, runtime_endpoints.bearer_token, identity)
    headers = {"Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'}
    group = {"group_id": "namespace-access-" + uuid4().hex}
    groups = "/api/admin/groups"
    namespaces = "/api/admin/filesystem/namespaces"
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as rest:
        rest.post(groups, json=group).raise_for_status()
        try:
            created = rest.post(namespaces, json={"name": "access-" + uuid4().hex, "groups": []}).raise_for_status().json()
            try:
                stored = rest.get("/api/admin/permissions/group-grants", params=group).raise_for_status()
                async with mcp_client(url, token) as admin:
                    read = await admin.call_tool("admin_inspect", {"request": {"operation": "read_group_grants", **group}})
                    assert read.structured_content is not None
                    snapshot = read.structured_content["result"]["result"]
                    assert snapshot == {**stored.json(), "instance_id": stored.headers["Group-Instance"]}
                    catalogue = rest.get("/api/admin/permissions/skill-grants", params=group).raise_for_status()
                    skills = await admin.call_tool("admin_discover", {"request": {
                        "operation": "list_published_skills", **group,
                    }})
                    assert skills.structured_content is not None
                    page = skills.structured_content["result"]["result"]
                    assert page["group_id"] == group["group_id"]
                    assert page["instance_id"] == catalogue.headers["Group-Instance"]
                    assert page["items"] == catalogue.json()["items"][:20]
                    assert bool(page["next_cursor"]) == (len(catalogue.json()["items"]) > 20)
                    applied = await admin.call_tool("admin_apply", {"request": {
                        "operation": "patch_group_grant", **group, "instance_id": snapshot["instance_id"],
                        "patch": {
                            "operation": "set_namespace_access", "access": "read", "expected_revision": created["revision"],
                            "resource": {"kind": "filesystem_namespace", "namespace_id": created["id"]},
                        },
                    }})
                    assert not applied.is_error
                policies = rest.get(namespaces).raise_for_status().json()["namespaces"]
                changed = next(item for item in policies if item["id"] == created["id"])
                assert changed["groups"] == [{**group, "access": "read"}]
            finally:
                policies = rest.get(namespaces).raise_for_status().json()["namespaces"]
                current = next(item for item in policies if item["id"] == created["id"])
                rest.request("DELETE", f'{namespaces}/{created["id"]}', json={
                    "expected_revision": current["revision"], "expected_root_revision": current["root_revision"],
                }).raise_for_status()
        finally:
            rest.request("DELETE", groups, json=group).raise_for_status()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", sorted(ADMINISTRATOR_REQUESTS))
async def test_verified_administrator_tools_remain_authorized_only_on_administrator_endpoint(
    runtime_endpoints: RuntimeEndpoints, tool_name: str,
) -> None:
    member_bearer = os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN")
    if not member_bearer:
        pytest.skip("Requires the verified-user runtime stage")
    request = ADMINISTRATOR_REQUESTS[tool_name]
    arguments: dict[str, Any] = {"request": request}
    administrator_tools = set(ADMINISTRATOR_REQUESTS)
    context = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(
        base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=context, timeout=30,
    ) as identity:
        administrator_token = proxy_token(
            runtime_endpoints.admin_mcp_url, runtime_endpoints.bearer_token, identity,
        )
        async with mcp_client(runtime_endpoints.admin_mcp_url, administrator_token) as administrator:
            descriptors = {tool.name: tool for tool in await administrator.list_tools()}
            if runtime_endpoints.admin_mcp_url != runtime_endpoints.mcp_url:
                assert set(descriptors) == administrator_tools
            else:
                assert administrator_tools <= set(descriptors)
            result = await administrator.call_tool(tool_name, arguments)
            assert result.is_error is False
            output_schema = descriptors[tool_name].output_schema
            assert output_schema is not None
            Draft202012Validator(output_schema).validate(result.structured_content)
            operation_result = result.structured_content["result"]
            assert operation_result["operation"] == request["operation"]
            payload = operation_result["result"]
            if tool_name == "admin_discover":
                assert CONNECTOR in [entry["connector"] for entry in payload]
            else:
                assert payload["connector"] == CONNECTOR
            assert result.meta["computerlove.tech/umbod"]["guidance"]["outcome"] == "success"
            if tool_name == "admin_inspect":
                group_id = f"missing-{uuid4().hex}"
                query = {"operation": "read_group_permissions", "group_id": group_id}
                for selector, expected in (
                    ({}, {"group_id": group_id, "connector_ids": [], "capabilities": []}),
                    ({"resource_kind": "all"}, {"group_id": group_id, "resource_kind": "all", "grants": []}),
                ):
                    grants = await administrator.call_tool(tool_name, {"request": {**query, **selector}})
                    assert grants.is_error is False
                    Draft202012Validator(output_schema).validate(grants.structured_content)
                    assert grants.structured_content["result"]["result"] == expected

        if runtime_endpoints.admin_mcp_url != runtime_endpoints.mcp_url:
            public_token = proxy_token(
                runtime_endpoints.mcp_url, runtime_endpoints.bearer_token, identity,
            )
            async with mcp_client(runtime_endpoints.mcp_url, public_token) as public:
                assert not administrator_tools & {tool.name for tool in await public.list_tools()}
                denied = await public.call_tool(tool_name, arguments, raise_on_error=False)
                assert denied.is_error is True
                assert denied.content[0].text == (
                    f"Authorization failed for tool '{tool_name}': not found or not authorized"
                )

        member_token = proxy_token(runtime_endpoints.admin_mcp_url, member_bearer, identity)
        async with mcp_client(runtime_endpoints.admin_mcp_url, member_token) as member:
            assert not administrator_tools & {tool.name for tool in await member.list_tools()}
            denied = await member.call_tool(tool_name, arguments, raise_on_error=False)
            assert denied.is_error is True
            expected_error = (
                f"Unknown tool: '{tool_name}'"
                if runtime_endpoints.admin_mcp_url != runtime_endpoints.mcp_url
                else f"Authorization failed for tool '{tool_name}': not found or not authorized"
            )
            assert denied.content[0].text == expected_error
