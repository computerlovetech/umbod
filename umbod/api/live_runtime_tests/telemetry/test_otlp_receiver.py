import gzip
import json

import httpx2
import pytest
from pydantic import JsonValue

from live_runtime_tests.support.endpoints import RuntimeEndpoints

pytestmark = pytest.mark.live_development


_RUNTIME_SIGNALS: dict[str, tuple[str, str, str, dict[str, JsonValue]]] = {
    "logs": (
        "resourceLogs",
        "scopeLogs",
        "logRecords",
        {
            "eventName": "codex.skill_invocation",
            "body": {"stringValue": "runtime export"},
            "attributes": [{"key": "skill.name", "value": {"stringValue": "runtime-fixture-skill"}}],
        },
    ),
    "metrics": (
        "resourceMetrics",
        "scopeMetrics",
        "metrics",
        {
            "name": "runtime.count",
            "sum": {
                "aggregationTemporality": 1,
                "isMonotonic": True,
                "dataPoints": [{"asInt": "1"}],
            },
        },
    ),
    "traces": (
        "resourceSpans",
        "scopeSpans",
        "spans",
        {
            "name": "runtime.operation",
            "traceId": "1234567890abcdef1234567890abcdef",
            "spanId": "1234567890abcdef",
            "kind": 1,
        },
    ),
}


def _runtime_export(signal: str) -> dict[str, JsonValue]:
    marker: dict[str, JsonValue] = {
        "attributes": [
            {"key": "service.name", "value": {"stringValue": "umbod-otlp-runtime"}},
            {
                "key": "test.marker",
                "value": {
                    "stringValue": f"umbod-otlp-runtime-{signal}",
                },
            }
        ],
    }
    resource_key, scope_key, item_key, item = _RUNTIME_SIGNALS[signal]
    return {resource_key: [{"resource": marker, scope_key: [{item_key: [item]}]}]}


@pytest.mark.parametrize("signal", ["logs", "metrics", "traces"])
@pytest.mark.parametrize("compressed", [False, True])
def test_running_receiver_accepts_authenticated_exports(
    runtime_endpoints: RuntimeEndpoints,
    otlp_bearer_token: str,
    signal: str,
    compressed: bool,
) -> None:
    body = json.dumps(_runtime_export(signal)).encode()
    headers = {
        "Authorization": f"Bearer {otlp_bearer_token}",
        "Content-Type": "application/json",
    }
    if compressed:
        body = gzip.compress(body)
        headers["Content-Encoding"] = "gzip"
    response = httpx2.post(
        f"{runtime_endpoints.otlp_base_url}/v1/{signal}",
        content=body,
        headers=headers,
        timeout=10,
    )
    assert response.status_code == 200, response.text
    assert response.json() == {}
    assert response.headers["content-type"] == "application/json"


def test_local_opt_in_accepts_missing_credentials(runtime_endpoints: RuntimeEndpoints) -> None:
    response = httpx2.post(f"{runtime_endpoints.otlp_base_url}/v1/logs", json={}, timeout=10)
    assert response.status_code == 200


@pytest.mark.parametrize("signal", ["logs", "metrics", "traces"])
@pytest.mark.parametrize("credential", ["user", "former-shared-secret", "malformed"])
def test_local_opt_in_rejects_invalid_credentials(
    runtime_endpoints: RuntimeEndpoints, signal: str, credential: str,
) -> None:
    authorization = {
        "user": f"Bearer {runtime_endpoints.bearer_token}",
        "former-shared-secret": "Bearer former-shared-collector-secret",
        "malformed": "Basic invalid",
    }
    response = httpx2.post(
        f"{runtime_endpoints.otlp_base_url}/v1/{signal}",
        json={},
        headers={"Authorization": authorization[credential]},
        timeout=10,
    )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("signal", ["logs", "metrics", "traces"])
def test_running_receiver_rejects_malformed_json(
    runtime_endpoints: RuntimeEndpoints, otlp_bearer_token: str, signal: str
) -> None:
    response = httpx2.post(
        f"{runtime_endpoints.otlp_base_url}/v1/{signal}",
        content=b"not-json",
        headers={
            "Authorization": f"Bearer {otlp_bearer_token}",
            "Content-Type": "application/json",
        },
        timeout=10,
    )
    assert response.status_code == 400
    assert set(response.json()) == {"code", "message"}


@pytest.mark.parametrize("signal", ["logs", "metrics", "traces"])
@pytest.mark.parametrize("prefix", ["/v1", "/api/v1"])
def test_running_public_api_does_not_expose_ingestion(
    runtime_endpoints: RuntimeEndpoints, otlp_bearer_token: str, signal: str, prefix: str
) -> None:
    response = httpx2.post(
        f"{runtime_endpoints.api_base_url}{prefix}/{signal}",
        json={},
        headers={"Authorization": f"Bearer {otlp_bearer_token}"},
        timeout=10,
    )
    assert response.status_code == 404


@pytest.mark.parametrize("method,path", [("GET", "/system/health"), ("GET", "/api/admin/activity/summary"), ("POST", "/mcp")])
def test_running_collector_does_not_expose_application_routes(
    runtime_endpoints: RuntimeEndpoints, otlp_bearer_token: str, method: str, path: str
) -> None:
    response = httpx2.request(
        method, f"{runtime_endpoints.otlp_base_url}{path}",
        headers={"Authorization": f"Bearer {otlp_bearer_token}"},
        timeout=10,
    )
    assert response.status_code == 404
