import os
import sys
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep, time_ns
from uuid import uuid4

import httpx2

SIGNALS = ("logs", "metrics", "traces")
TOKEN_PATH = "/api/me/personal-access-tokens"


def main() -> None:
    public_base, collector_base = sys.argv[1:]
    with httpx2.Client(base_url=public_base, timeout=10, trust_env=False) as api:
        assert api.get("/system/health").status_code == 200
        for prefix in ("/v1/", "/api/v1/"):
            for signal in SIGNALS:
                assert api.post(prefix + signal, json={}).status_code == 404
        if collector_base == "disabled":
            return
        api.headers["Authorization"] = "Bearer " + os.environ["UMBOD_MCP_TEST_BEARER_TOKEN"]
        with httpx2.Client(base_url=collector_base, timeout=10, trust_env=False) as collector:
            verify_collector(api, collector)


def verify_collector(api: httpx2.Client, collector: httpx2.Client) -> None:
    for path in ("/health", "/ready"):
        assert collector.get(path).status_code == 200
    for signal in SIGNALS:
        path = "/v1/" + signal
        assert collector.post(path, json={}).status_code == 401
        invalid = collector.post(path, json={}, headers={"Authorization": "Bearer arbitrary"})
        assert invalid.status_code == 401, invalid.status_code
    response = api.post(TOKEN_PATH, json={
        "name": "Helm collector verification",
        "permissions": {"telemetry": "write"},
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
    })
    assert response.status_code == 201, response.status_code
    issued = response.json()
    try:
        collector.headers["Authorization"] = "Bearer " + issued["token"]
        for path in ("/api/admin/activity/summary", "/system/health"):
            assert collector.get(path).status_code == 404
        assert collector.post("/mcp", json={}).status_code == 404
        for signal in SIGNALS:
            assert collector.post("/v1/" + signal, json={}).status_code == 200
        verify_shared_analytics(api, collector)
    finally:
        assert api.delete(TOKEN_PATH + "/" + issued["metadata"]["token_id"]).status_code == 204


def verify_shared_analytics(api: httpx2.Client, collector: httpx2.Client) -> None:
    tool = "helm-cohost-" + uuid4().hex
    payload = {"resourceLogs": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "codex"}}]},
        "scopeLogs": [{"logRecords": [{
            "timeUnixNano": str(time_ns()),
            "eventName": "codex.tool_result",
            "attributes": [
                {"key": "tool.name", "value": {"stringValue": tool}},
                {"key": "success", "value": {"boolValue": True}},
            ],
        }]}],
    }]}
    assert collector.post("/v1/logs", json=payload).status_code == 200
    now = datetime.now(timezone.utc)
    selection = {
        "from": (now - timedelta(minutes=5)).isoformat(),
        "to": (now + timedelta(minutes=5)).isoformat(),
        "tool": tool, "operation": "execute_tool", "outcome": "success",
    }
    deadline = monotonic() + 30
    while True:
        response = api.get("/api/admin/activity/summary", params=selection)
        assert response.status_code == 200, response.status_code
        count = response.json()["totals"]["tool_executions"]
        if count:
            assert count == 1
            return
        assert monotonic() < deadline, "Collector export missing from Activity"
        sleep(0.25)


if __name__ == "__main__":
    main()
