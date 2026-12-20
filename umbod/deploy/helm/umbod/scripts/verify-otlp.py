import os
import sys
from datetime import datetime, timedelta, timezone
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
        for path in ("/api/admin/telemetry/log-counts", "/system/health", "/mcp"):
            assert collector.post(path, json={}).status_code == 404
        for signal in SIGNALS:
            assert collector.post("/v1/" + signal, json={}).status_code == 200
        verify_shared_analytics(api, collector)
    finally:
        assert api.delete(TOKEN_PATH + "/" + issued["metadata"]["token_id"]).status_code == 204


def verify_shared_analytics(api: httpx2.Client, collector: httpx2.Client) -> None:
    source = "helm-cohost-" + uuid4().hex
    payload = {"resourceLogs": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": source}}]},
        "scopeLogs": [{"logRecords": [{
            "timeUnixNano": "1767226200000000000",
            "body": {"stringValue": "shared analytics check"},
        }]}],
    }]}
    assert collector.post("/v1/logs", json=payload).status_code == 200
    response = api.post("/api/admin/telemetry/log-counts", json={
        "time_range": {"start": "2026-01-01T00:00:00Z", "end": "2026-01-02T00:00:00Z"},
        "filters": [{"dimension": "source", "values": [source]}],
        "group_by": [],
        "bucketing": {"kind": "none"},
        "pagination": {"limit": 10, "offset": 0},
    })
    assert response.status_code == 200, response.status_code
    assert response.json() == {"rows": [{"groups": [], "count": 1, "bucket": {"kind": "none"}}], "has_more": False}


if __name__ == "__main__":
    main()
