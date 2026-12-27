import os
from typing import Any, Literal

import httpx2
from fastmcp import Client

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.filesystem.homes import NAMESPACE_ADMIN
from live_runtime_tests.support.mcp import checked

_REVIEWS = "/api/admin/connector-deletion-reviews"
_ACTION_REVIEWS = "/api/admin/action-reviews"
_Kind = Literal["downstream_mcp", "sdk"]


def workspace_client(runtime_endpoints: RuntimeEndpoints) -> httpx2.Client:
    return httpx2.Client(
        base_url=runtime_endpoints.api_base_url, timeout=30,
        headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"},
    )


def workspace_headers() -> dict[str, str]:
    return {
        "Origin": os.environ["UMBOD_TEST_PUBLIC_SITE_ORIGIN"],
        "Sec-Fetch-Site": "same-origin",
        "X-Umbod-Web-Request": "1",
    }


def prepare_group_deletion(client: httpx2.Client, group_id: str, revision: int) -> httpx2.Response:
    return client.post(_ACTION_REVIEWS, headers=workspace_headers(), json={
        "operation": "delete_group", "group_id": group_id, "expected_revision": revision,
    })


def prepare_mapping_reset(client: httpx2.Client, expected_revision: str) -> httpx2.Response:
    return client.post(_ACTION_REVIEWS, headers=workspace_headers(), json={
        "operation": "reset_provider_group_mappings", "expected_revision": expected_revision,
    })


def delete_group(client: httpx2.Client, group_id: str) -> None:
    groups = checked(client.get("/api/admin/groups"))["groups"]
    group, = (item for item in groups if item["group_id"] == group_id)
    review = checked(prepare_group_deletion(client, group_id, group["revision"]))
    assert review["operation"] == "delete_group" and review["status"] == "pending"
    assert review["target"] == {key: group[key] for key in ("group_id", "label", "revision")}
    approve_action(client, review, {"group_id": group_id, "deleted": True})


def delete_namespace(client: httpx2.Client, namespace_id: str) -> None:
    namespaces = checked(client.get(NAMESPACE_ADMIN))["namespaces"]
    namespace, = (item for item in namespaces if item["id"] == namespace_id)
    identity = {"namespace_id": namespace_id}
    review = checked(client.post(_ACTION_REVIEWS, headers=workspace_headers(), json={
        "operation": "delete_namespace", **identity,
        "expected_revision": namespace["revision"], "expected_root_revision": namespace["root_revision"],
    }))
    assert review["operation"] == "delete_namespace" and review["status"] == "pending"
    assert review["target"] == {
        **identity, "name": namespace["name"], "revision": namespace["revision"], "root_revision": namespace["root_revision"],
    }
    approve_action(client, review, {**identity, "deleted": True})


def delete_skill_source(client: httpx2.Client, source_id: str, version: int) -> None:
    identity = {"source_id": source_id}
    review = checked(client.post(_ACTION_REVIEWS, headers=workspace_headers(), json={
        "operation": "delete_skill_source", **identity, "expected_configuration_version": version,
    }))
    assert review["operation"] == "delete_skill_source" and review["status"] == "pending"
    assert review["target"]["source_id"] == source_id and review["target"]["configuration_version"] == version
    approve_action(client, review, {**identity, "deleted": True})


def approve_action(client: httpx2.Client, review: dict[str, Any], receipt: dict[str, Any]) -> None:
    interaction_id = review["interaction_id"]
    result = checked(client.post(
        f"{_ACTION_REVIEWS}/{interaction_id}/decision", headers=workspace_headers(), json={"decision": "approve"},
    ))
    assert result["interaction_id"] == interaction_id
    assert result["status"] == "completed" and result["mutation"] == "completed"
    assert result["receipt"] == receipt


def prepare_deletion(client: httpx2.Client, kind: _Kind, connector_id: str) -> httpx2.Response:
    response = client.post(_REVIEWS, headers=workspace_headers(), json={
        "connector_kind": kind, "connector_id": connector_id,
    })
    assert response.headers["cache-control"] == "no-store"
    return response


def approve_deletion(client: httpx2.Client, prepared: httpx2.Response, kind: _Kind, connector_id: str) -> None:
    review = checked(prepared)
    assert review["mechanism"] == "browser_review"
    assert review["status"] == "pending" and review["mutation"] == "not_started"
    assert review["target"]["connector_kind"] == kind
    assert review["target"]["connector_id"] == connector_id
    assert review["consequences"]
    interaction_id = review["interaction_id"]
    result = checked(client.post(
        f"{_REVIEWS}/{interaction_id}/decision", headers=workspace_headers(), json={"decision": "approve"},
    ))
    assert result["interaction_id"] == interaction_id
    assert result["status"] == "completed" and result["mutation"] == "completed"
    assert result["receipt"] == {
        "connector": {"connector_kind": kind, "connector_id": connector_id}, "deleted": True,
    }


def delete_downstream(client: httpx2.Client, connector_id: str) -> None:
    pending = prepare_deletion(client, "downstream_mcp", connector_id)
    approve_deletion(client, pending, "downstream_mcp", connector_id)


async def browser_handoff(admin: Client[Any], request: dict[str, Any]) -> dict[str, Any]:
    response = await admin.session.call_tool("admin_apply", request, allow_input_required=True, read_timeout_seconds=30)
    assert response.result_type == "complete" and not response.is_error
    assert response.structured_content is not None
    assert response.structured_content["result"]["operation"] == request["request"]["operation"]
    handoff = response.structured_content["result"]["result"]
    assert handoff["status"] == "waiting_for_user"
    assert handoff["mechanism"] == "browser_review"
    return handoff


def open_deletion_review(browser: httpx2.Client, handoff: dict[str, Any], collection: str) -> str:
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


async def assert_action_receipt(
    admin: Client[Any], request: dict[str, Any], target: dict[str, Any], identity: dict[str, Any],
) -> None:
    operation = "delete_sdk_target_binding" if "delete_sdk_target_binding" in request else request["operation"]
    await assert_browser_receipt(admin, request, operation, target, {**identity, "deleted": True})


async def assert_browser_receipt(
    admin: Client[Any], request: dict[str, Any], operation: str, target: dict[str, Any], receipt: dict[str, Any],
) -> None:
    handoff = await browser_handoff(admin, {"request": request})
    headers = {"Authorization": f'Bearer {os.environ["UMBOD_TEST_BEARER_TOKEN_B"]}'}
    with httpx2.Client(base_url=os.environ["UMBOD_TEST_API_B_BASE_URL"], headers=headers, timeout=30) as browser:
        path = open_deletion_review(browser, handoff, "action-reviews")
        pending = browser.get(path).raise_for_status().json()
        assert pending["operation"] == operation and pending["status"] == "pending"
        assert pending["target"] == target
        assert pending["mutation"] == "not_started" and pending["receipt"] is None
        outcome = browser.post(f"{path}/decision", json={"decision": "approve"}).raise_for_status().json()
    inspected = await admin.call_tool("admin_inspect", {"request": {
        "operation": "read_interaction", "interaction_id": handoff["interaction_id"],
    }})
    assert inspected.structured_content is not None
    review = inspected.structured_content["result"]["result"]
    assert review["operation"] == outcome["operation"] == operation
    assert review["target"] == outcome["target"] == target
    assert review["interaction_id"] == outcome["interaction_id"] == handoff["interaction_id"]
    assert review["status"] == review["mutation"] == "completed"
    assert review["receipt"] == outcome["receipt"] == receipt
