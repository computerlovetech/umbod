from datetime import datetime, timedelta, timezone
from time import monotonic, sleep
from typing import TypedDict

import httpx2


class Operation(TypedDict):
    id: str
    tool: str | None
    outcome: str
    kind: str


def activity_window() -> dict[str, str]:
    now = datetime.now(timezone.utc)
    return {
        "from": (now - timedelta(minutes=5)).isoformat(),
        "to": (now + timedelta(minutes=5)).isoformat(),
    }


def export_tool(
    url: str, headers: dict[str, str], tool: str, timestamp: str, success: bool,
) -> None:
    exported = httpx2.post(
        url + "/v1/logs", headers=headers, timeout=10,
        json={"resourceLogs": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "codex"}}]},
            "scopeLogs": [{"logRecords": [{
                "timeUnixNano": timestamp, "eventName": "codex.tool_result",
                "attributes": [
                    {"key": "tool.name", "value": {"stringValue": tool}},
                    {"key": "conversation.id", "value": {"stringValue": tool}},
                    {"key": "call_id", "value": {"stringValue": tool}},
                    {"key": "success", "value": {"boolValue": success}},
                ],
            }]}],
        }]},
    )
    assert exported.status_code == 200


def wait_for_operation_detail(
    client: httpx2.Client, scope: str, selection: dict[str, str],
) -> httpx2.Response:
    path = f"/api/{scope}/activity/operations"
    deadline = monotonic() + 30
    while monotonic() < deadline:
        response = client.get(path, params=selection)
        assert response.status_code == 200
        page = response.json()
        if page["items"]:
            operation, = page["items"]
            detail = client.get(path + "/" + operation["id"], params={"snapshot": page["snapshot"]})
            if detail.status_code != 410:
                assert detail.status_code == 200
                assert detail.json()["operation"] == operation
                return detail
        sleep(0.25)
    raise AssertionError("Activity detail unavailable before deadline")


def wait_for_operations(
    client: httpx2.Client, scope: str, selection: dict[str, str], expected: int,
) -> list[Operation]:
    deadline = monotonic() + 30
    while True:
        response = client.get(f"/api/{scope}/activity/operations", params=selection)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        items = response.json()["items"]
        if len(items) >= expected:
            assert len(items) == expected
            return items
        assert monotonic() < deadline, f"Expected {expected} operations, found {len(items)}"
        sleep(0.25)
