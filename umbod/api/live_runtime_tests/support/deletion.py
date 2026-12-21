import os
from typing import Any, Literal

import httpx2

from live_runtime_tests.support.endpoints import RuntimeEndpoints
from live_runtime_tests.support.filesystem.homes import NAMESPACE_ADMIN
from live_runtime_tests.support.mcp import checked

_REVIEWS = "/api/admin/connector-deletion-reviews"
_ACTION_REVIEWS = "/api/admin/action-reviews"
_Kind = Literal["downstream_mcp", "portable"]


def workspace_client(runtime_endpoints: RuntimeEndpoints) -> httpx2.Client:
    return httpx2.Client(
        base_url=runtime_endpoints.api_base_url, timeout=30,
        headers={"Authorization": f"Bearer {runtime_endpoints.bearer_token}"},
    )


def _workspace_headers() -> dict[str, str]:
    return {
        "Origin": os.environ["UMBOD_TEST_PUBLIC_SITE_ORIGIN"],
        "Sec-Fetch-Site": "same-origin",
        "X-Umbod-Web-Request": "1",
    }


def prepare_group_deletion(client: httpx2.Client, group_id: str, revision: int) -> httpx2.Response:
    return client.post(_ACTION_REVIEWS, headers=_workspace_headers(), json={
        "operation": "delete_group", "group_id": group_id, "expected_revision": revision,
    })


def delete_group(client: httpx2.Client, group_id: str) -> None:
    groups = checked(client.get("/api/admin/groups"))["groups"]
    group, = (item for item in groups if item["group_id"] == group_id)
    review = checked(prepare_group_deletion(client, group_id, group["revision"]))
    assert review["operation"] == "delete_group" and review["status"] == "pending"
    assert review["target"] == {key: group[key] for key in ("group_id", "label", "revision")}
    _approve_action(client, review, {"group_id": group_id})


def delete_namespace(client: httpx2.Client, namespace_id: str) -> None:
    namespaces = checked(client.get(NAMESPACE_ADMIN))["namespaces"]
    namespace, = (item for item in namespaces if item["id"] == namespace_id)
    identity = {"namespace_id": namespace_id}
    review = checked(client.post(_ACTION_REVIEWS, headers=_workspace_headers(), json={
        "operation": "delete_namespace", **identity,
        "expected_revision": namespace["revision"], "expected_root_revision": namespace["root_revision"],
    }))
    assert review["operation"] == "delete_namespace" and review["status"] == "pending"
    assert review["target"] == {
        **identity, "name": namespace["name"], "revision": namespace["revision"], "root_revision": namespace["root_revision"],
    }
    _approve_action(client, review, identity)


def _approve_action(client: httpx2.Client, review: dict[str, Any], identity: dict[str, str]) -> None:
    interaction_id = review["interaction_id"]
    result = checked(client.post(
        f"{_ACTION_REVIEWS}/{interaction_id}/decision", headers=_workspace_headers(), json={"decision": "approve"},
    ))
    assert result["interaction_id"] == interaction_id
    assert result["status"] == "completed" and result["mutation"] == "completed"
    assert result["receipt"] == {**identity, "deleted": True}


def prepare_deletion(client: httpx2.Client, kind: _Kind, connector_id: str) -> httpx2.Response:
    response = client.post(_REVIEWS, headers=_workspace_headers(), json={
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
        f"{_REVIEWS}/{interaction_id}/decision", headers=_workspace_headers(), json={"decision": "approve"},
    ))
    assert result["interaction_id"] == interaction_id
    assert result["status"] == "completed" and result["mutation"] == "completed"
    assert result["receipt"] == {
        "connector": {"connector_kind": kind, "connector_id": connector_id}, "deleted": True,
    }


def delete_downstream(client: httpx2.Client, connector_id: str) -> None:
    pending = prepare_deletion(client, "downstream_mcp", connector_id)
    approve_deletion(client, pending, "downstream_mcp", connector_id)
