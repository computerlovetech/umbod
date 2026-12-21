import os
import ssl
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from fastmcp import Client
from jsonschema import Draft202012Validator

from live_runtime_tests.support.deletion import delete_downstream, delete_group, delete_namespace, workspace_client
from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.filesystem.homes import NAMESPACE_ADMIN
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


async def _read_setup(author: Client, setup_id: str) -> dict[str, Any]:
    status = await author.call_tool("admin_inspect", {"request": {
        "operation": "read_setup", "setup_id": setup_id,
    }})
    assert status.structured_content is not None
    return status.structured_content["result"]["result"]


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
            path = f"/api/admin/connector-proposals/{setup_id}"
            assert proposal["mechanism"] == "browser_review"
            assert proposal["review_url"].endswith(f"{path}/review")
            headers = {"Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'}
            with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as browser:
                navigation = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "cross-site"}
                shell = browser.get(f"{path}/review", headers=navigation).raise_for_status()
                assert shell.headers["content-type"].startswith("text/html")
                assert "umbod-personal-oauth-review-v2" in shell.text
                browser.headers.update({
                    "Origin": proposal["review_url"].removesuffix(f"{path}/review"),
                    "X-Umbod-Web-Request": "1", "Sec-Fetch-Site": "same-origin",
                })
                review = browser.get(path).raise_for_status().json()
                assert review["endpoint_url"] == endpoint
                assert review["authentication"] == {"auth_type": "oauth", "authorization_mode": "personal"}
                policy = {"requested_scopes": [], "client": {"kind": "dynamic_public"}}
                created = browser.post("/api/admin/connectors/mcp/personal-oauth", headers={"X-Umbod-Setup-Id": setup_id}, json={
                    "metadata": metadata, "configuration": {"endpoint_url": endpoint, "oauth_configuration": policy},
                }).raise_for_status().json()
                connector_id = created["connector"]["connector_id"]
                try:
                    assert created["connector"]["publication_status"] == "unpublished"
                    assert created["setup"]["state"]["status"] == "failed"
                    receipt = await _read_setup(author, setup_id)
                    assert receipt["status"] == "registered" and receipt["connector_id"] == connector_id
                    assert receipt["saved_policy_revision"] == created["policy"]["revision"]
                    oauth = receipt["personal_oauth"]
                    assert oauth["observation"] == "current" and oauth["outcome"] == "failed"
                    assert oauth["next_action"] == "retry_check"
                    inspected = await author.call_tool("admin_inspect", {"request": {
                        "operation": "read_connector_configuration",
                        "connector": {"connector_kind": "downstream_mcp", "connector_id": connector_id},
                    }})
                    assert inspected.structured_content is not None
                    state = inspected.structured_content["result"]["result"]
                    assert state["publication_state"] == "unpublished"
                    assert state["can_publish"] is False and state["diagnostic"] == "oauth_setup_required"
                    setup = state["setup"]
                    revision = setup["personal_oauth"]["policy"]["revision"]
                    proposed = await author.call_tool("admin_apply", {"request": {
                        "operation": "update_connector_configuration",
                        "proposal": {
                            "operation": "configure", "connector": state["connector"], "idempotency_key": str(uuid4()),
                            "expected_revision": setup["revision"], "expected_policy_revision": revision,
                            "configuration": {"personal_oauth": {"requested_scopes": ["read", "write"]}},
                        },
                    }})
                    assert proposed.structured_content is not None
                    edit = proposed.structured_content["result"]["result"]
                    edit_path = f'/api/admin/connector-proposals/{edit["setup_id"]}'
                    assert edit["review_url"].endswith(f"{edit_path}/review")
                    review = browser.get(edit_path).raise_for_status().json()
                    assert review["policy"]["revision"] == revision
                    assert review["personal_oauth"]["prefill"]["requested_scopes"] == ["read", "write"]
                    saved = browser.post(f"{edit_path}/approve", json={
                        "review_version": review["review_version"], "expected_revision": review["expected_revision"],
                        "expected_policy_revision": review["expected_policy_revision"], "confirm_replacement": True,
                        "settings": {**policy, "requested_scopes": ["read"]},
                    }).raise_for_status().json()
                    assert saved["policy"]["requested_scopes"] == ["read"]
                    assert saved["policy"]["revision"] != revision
                    assert saved["connector"]["publication_status"] == "unpublished"
                    updated = await _read_setup(author, edit["setup_id"])
                    assert updated["status"] == "registered" and updated["connector_id"] == connector_id
                    assert updated["saved_policy_revision"] == saved["policy"]["revision"]
                    assert updated["personal_oauth"]["observation"] == "current"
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
                    delete_downstream(browser, connector_id)


@pytest.fixture
def disposable_connector(runtime_endpoints: RuntimeEndpoints) -> Iterator[dict[str, str]]:
    if not os.environ.get("UMBOD_TEST_MEMBER_BEARER_TOKEN"):
        pytest.skip("Requires the verified-user runtime stage")
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    path = "/api/admin/connectors/mcp"
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=30) as rest:
        created = rest.post(f"{path}/personal-oauth", json={
            "metadata": {
                "display_name": "Deletion test", "capability_description": "Browser deletion review",
                "public_path": f"/mcp/proxies/deletion-{uuid4().hex}",
            },
            "configuration": {"endpoint_url": "https://deletion.invalid/mcp"},
        }).raise_for_status().json()
        connector_id = created["connector"]["connector_id"]
        try:
            yield {"connector_kind": "downstream_mcp", "connector_id": connector_id}
        finally:
            inventory = rest.get(f"/api/admin/connectors/inventory/downstream_mcp/{connector_id}")
            if inventory.status_code != 404:
                inventory.raise_for_status()
                delete_downstream(rest, connector_id)


def _signed_admin(runtime_endpoints: RuntimeEndpoints) -> Client[Any]:
    url = runtime_endpoints.admin_mcp_url
    context = ssl.create_default_context(cafile=os.environ["UMBOD_TEST_PERSONAL_CA"])
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_PERSONAL_URL"], verify=context, timeout=30) as identity:
        token = proxy_token(url, runtime_endpoints.bearer_token, identity)
    return mcp_client(url, token)


async def _browser_handoff(admin: Client[Any], request: dict[str, Any]) -> dict[str, Any]:
    response = await admin.session.call_tool("admin_apply", request, allow_input_required=True, read_timeout_seconds=30)
    assert response.result_type == "complete" and not response.is_error
    assert response.structured_content is not None
    handoff = response.structured_content["result"]["result"]
    assert handoff["status"] == "waiting_for_user"
    assert handoff["mechanism"] == "browser_review"
    return handoff


def _open_deletion_review(browser: httpx2.Client, handoff: dict[str, Any], collection: str) -> str:
    path = f'/api/admin/{collection}/{handoff["interaction_id"]}'
    assert handoff["review_url"].endswith(f"{path}/review")
    navigation = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "cross-site"}
    shell = browser.get(f"{path}/review", headers=navigation).raise_for_status()
    assert shell.headers["content-type"].startswith("text/html")
    assert shell.headers["cache-control"] == "no-store"
    assert "<script" in shell.text
    browser.headers.update({
        "Origin": handoff["review_url"].removesuffix(f"{path}/review"),
        "X-Umbod-Web-Request": "1", "Sec-Fetch-Site": "same-origin",
    })
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize(("decision", "status"), [("approve", "completed"), ("cancel", "cancelled")])
async def test_connector_deletion_without_elicitation_uses_one_authenticated_browser_review(
    runtime_endpoints: RuntimeEndpoints, disposable_connector: dict[str, str], decision: str, status: str,
) -> None:
    async with _signed_admin(runtime_endpoints) as admin:
        inventory = {"request": ADMINISTRATOR_REQUESTS["admin_discover"]}
        before = await admin.call_tool("admin_discover", inventory)
        assert before.structured_content is not None
        entries = before.structured_content["result"]["result"]
        assert disposable_connector in [entry["connector"] for entry in entries]
        request = {"request": {"operation": "delete_connector", "connector": disposable_connector}}
        handoff = await _browser_handoff(admin, request)
        inspect = {"request": {"operation": "read_interaction", "interaction_id": handoff["interaction_id"]}}
        headers = {"Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'}
        with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as browser:
            path = _open_deletion_review(browser, handoff, "connector-deletion-reviews")
            pending = browser.get(path).raise_for_status().json()
            assert pending["status"] == "pending" and pending["mutation"] == "not_started"
            assert pending["interaction_id"] == handoff["interaction_id"]
            assert pending["expires_at"] == handoff["expires_at"]
            assert pending["target"]["connector_id"] == disposable_connector["connector_id"]
            assert pending["target"]["personal"] and pending["consequences"]
            member = {"Authorization": f'Bearer {os.environ["UMBOD_TEST_MEMBER_BEARER_TOKEN"]}'}
            assert browser.get(path, headers=member).status_code == 404
            submit = f"{path}/decision"
            assert browser.post(submit, headers=member, json={"decision": "approve"}).status_code == 404
            inspected = await admin.call_tool("admin_inspect", inspect)
            assert inspected.structured_content is not None
            assert inspected.structured_content["result"]["result"]["status"] == "pending"
            unchanged = await admin.call_tool("admin_discover", inventory)
            assert unchanged.structured_content == before.structured_content
            outcome = browser.post(submit, json={"decision": decision}).raise_for_status().json()
            assert outcome["status"] == status
            for repeated_decision in ("approve", "cancel"):
                replay = browser.post(submit, json={"decision": repeated_decision}).raise_for_status()
                assert replay.json() == outcome
        recovered = await admin.call_tool("admin_inspect", inspect)
        assert recovered.structured_content is not None
        review = recovered.structured_content["result"]["result"]
        assert review["status"] == status
        assert review["interaction_id"] == handoff["interaction_id"]
        after = await admin.call_tool("admin_discover", inventory)
        assert after.structured_content is not None
        if decision == "approve":
            assert review["mutation"] == "completed"
            assert review["receipt"] == {"connector": disposable_connector, "deleted": True}
            assert after.structured_content["result"]["result"] == [
                entry for entry in entries if entry["connector"] != disposable_connector
            ]
        else:
            assert review["mutation"] == "not_started" and review.get("receipt") is None
            assert after.structured_content == before.structured_content


async def _assert_action_receipt(
    admin: Client[Any], request: dict[str, Any], target: dict[str, Any], identity: dict[str, str],
) -> None:
    handoff = await _browser_handoff(admin, {"request": request})
    headers = {"Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'}
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as browser:
        path = _open_deletion_review(browser, handoff, "action-reviews")
        pending = browser.get(path).raise_for_status().json()
        assert pending["operation"] == request["operation"] and pending["status"] == "pending"
        assert pending["target"] == target
        assert pending["mutation"] == "not_started" and pending["receipt"] is None
        outcome = browser.post(f"{path}/decision", json={"decision": "approve"}).raise_for_status().json()
    inspected = await admin.call_tool("admin_inspect", {"request": {
        "operation": "read_interaction", "interaction_id": handoff["interaction_id"],
    }})
    assert inspected.structured_content is not None
    review = inspected.structured_content["result"]["result"]
    assert review["interaction_id"] == outcome["interaction_id"] == handoff["interaction_id"]
    assert review["status"] == review["mutation"] == "completed"
    assert review["receipt"] == outcome["receipt"] == {**identity, "deleted": True}


@pytest.mark.asyncio
async def test_namespace_deletion_receipt_crosses_signed_mcp_and_browser_workers(runtime_endpoints: RuntimeEndpoints) -> None:
    async with _signed_admin(runtime_endpoints) as admin:
        with workspace_client(runtime_endpoints) as rest:
            namespace = rest.post(NAMESPACE_ADMIN, json={
                "name": f"review-{uuid4().hex}", "description": "Browser review", "groups": [],
            }).raise_for_status().json()
            identity = {"namespace_id": namespace["id"]}
            try:
                await _assert_action_receipt(admin, {
                    "operation": "delete_namespace", **identity,
                    "expected_revision": namespace["revision"], "expected_root_revision": namespace["root_revision"],
                }, {
                    **identity, "name": namespace["name"],
                    "revision": namespace["revision"], "root_revision": namespace["root_revision"],
                }, identity)
                policies = rest.get(NAMESPACE_ADMIN).raise_for_status().json()["namespaces"]
                assert namespace["id"] not in {item["id"] for item in policies}
            finally:
                if any(item["id"] == namespace["id"] for item in rest.get(NAMESPACE_ADMIN).raise_for_status().json()["namespaces"]):
                    delete_namespace(rest, namespace["id"])


@pytest.mark.asyncio
async def test_group_deletion_receipt_crosses_signed_mcp_and_browser_workers(runtime_endpoints: RuntimeEndpoints) -> None:
    groups = "/api/admin/groups"
    group_id = f" review/{uuid4().hex} "
    target = {"group_id": group_id, "label": "Browser review"}
    async with _signed_admin(runtime_endpoints) as admin:
        with workspace_client(runtime_endpoints) as rest:
            rest.post(groups, json=target).raise_for_status()
            try:
                await _assert_action_receipt(admin, {
                    "operation": "delete_group", "group_id": group_id, "expected_revision": 1,
                }, {**target, "revision": 1}, {"group_id": group_id})
                assert group_id not in {item["group_id"] for item in rest.get(groups).raise_for_status().json()["groups"]}
            finally:
                if any(item["group_id"] == group_id for item in rest.get(groups).raise_for_status().json()["groups"]):
                    delete_group(rest, group_id)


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
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as rest:
        rest.post(groups, json=group).raise_for_status()
        try:
            created = rest.post(NAMESPACE_ADMIN, json={"name": "access-" + uuid4().hex, "groups": []}).raise_for_status().json()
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
                policies = rest.get(NAMESPACE_ADMIN).raise_for_status().json()["namespaces"]
                changed = next(item for item in policies if item["id"] == created["id"])
                assert changed["groups"] == [{**group, "access": "read"}]
            finally:
                delete_namespace(rest, created["id"])
        finally:
            delete_group(rest, group["group_id"])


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
