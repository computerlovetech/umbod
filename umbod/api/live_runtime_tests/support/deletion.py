import os
from typing import Literal

import httpx2

from live_runtime_tests.support.mcp import checked

_REVIEWS = "/api/admin/connector-deletion-reviews"
_Kind = Literal["downstream_mcp", "portable"]


def _workspace_headers() -> dict[str, str]:
    return {
        "Origin": os.environ["UMBOD_TEST_PUBLIC_SITE_ORIGIN"],
        "Sec-Fetch-Site": "same-origin",
        "X-Umbod-Web-Request": "1",
    }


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
