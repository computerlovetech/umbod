from datetime import datetime, timedelta, timezone
from time import time_ns
from uuid import uuid4

import httpx2
import pytest
from pydantic import JsonValue

from live_runtime_tests.support.activity import activity_window, export_tool, wait_for_operations
from live_runtime_tests.support.endpoints import RuntimeEndpoints

pytestmark = pytest.mark.live_development


def test_running_admin_activity_excludes_unowned_exports(
    runtime_endpoints: RuntimeEndpoints, otlp_bearer_token: str,
) -> None:
    tool = f"owned-{uuid4().hex}"
    selection = activity_window() | {"tool": tool}
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=10) as api:
        timestamp = str(time_ns())
        export_tool(runtime_endpoints.otlp_base_url, {}, tool, timestamp, False)
        export_tool(runtime_endpoints.otlp_base_url, {"Authorization": f"Bearer {otlp_bearer_token}"}, tool, timestamp, True)
        operation, = wait_for_operations(api, "admin", selection, 1)
        assert operation["tool"] == tool
        assert operation["outcome"] == "success"
        summary = api.get("/api/admin/activity/summary", params=selection)
        assert summary.status_code == 200
        assert summary.json()["totals"]["tool_executions"] == 1


@pytest.mark.parametrize("event,success,outcome", [
    ("claude_code.tool_result", {"stringValue": "false"}, "error"),
    ("codex.tool_result", {"boolValue": True}, "success"),
])
def test_running_activity_distinguishes_tool_results_from_decisions(
    runtime_endpoints: RuntimeEndpoints, otlp_bearer_token: str,
    event: str, success: dict[str, JsonValue], outcome: str,
) -> None:
    tool = f"tool-{uuid4().hex}"
    records: list[dict[str, JsonValue]] = [{
        "timeUnixNano": str(time_ns()),
        "eventName": "source-location" if name == event else event,
        "attributes": [
            {"key": "event.name", "value": {"stringValue": name}},
            {"key": "tool_name", "value": {"stringValue": tool}},
            {"key": "success", "value": success},
            {"key": "decision", "value": {"stringValue": "accept"}},
        ],
    } for name in (event, event.replace("tool_result", "tool_decision"))]
    _export(runtime_endpoints, otlp_bearer_token, records)
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    selection = activity_window() | {"tool": tool}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=10) as api:
        operation, = wait_for_operations(api, "admin", selection, 1)
    assert operation["kind"] == "execute_tool"
    assert operation["outcome"] == outcome


def _export(runtime: RuntimeEndpoints, token: str, records: list[dict[str, JsonValue]]) -> None:
    response = httpx2.post(
        runtime.otlp_base_url + "/v1/logs", timeout=10,
        headers={"Authorization": f"Bearer {token}"},
        json={"resourceLogs": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "runtime-harness"}}]},
            "scopeLogs": [{"logRecords": records}],
        }]},
    )
    assert response.status_code == 200


def test_running_another_harness_declares_activity_and_outcomes(
    runtime_endpoints: RuntimeEndpoints, otlp_bearer_token: str,
) -> None:
    tool = f"declared-{uuid4().hex}"
    records: list[dict[str, JsonValue]] = []
    for kind, outcome in (
        ("tool_call", "success"), ("file_read", "failure"), ("file_edit", "unknown"),
    ):
        records.append({
            "timeUnixNano": str(time_ns()),
            "eventName": "harness.operation", "severityText": "ERROR",
            "attributes": [
                {"key": "umbod.activity.kind", "value": {"stringValue": kind}},
                {"key": "umbod.activity.outcome", "value": {"stringValue": outcome}},
                {"key": "success", "value": {"boolValue": True}},
                {"key": "mcp.tool.name", "value": {"stringValue": tool}},
            ],
        })
    _export(runtime_endpoints, otlp_bearer_token, records)
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    selection = activity_window() | {"tool": tool}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=10) as api:
        operations = wait_for_operations(api, "admin", selection, 3)
    assert {item["kind"] for item in operations} == {"execute_tool"}
    assert {item["outcome"] for item in operations} == {"error", "success", "unknown"}


def test_running_model_usage_and_estimated_cost_logs_do_not_become_tool_activity(
    runtime_endpoints: RuntimeEndpoints, otlp_bearer_token: str,
) -> None:
    tool = f"model-{uuid4().hex}"
    records: list[dict[str, JsonValue]] = []
    instant = datetime.now(timezone.utc)
    timestamp = str(int(instant.timestamp()) * 1_000_000_000 + instant.microsecond * 1000)
    for event, attributes in (
        ("claude_code.api_request", (
            ("model", {"stringValue": "claude-sonnet-4-6"}),
            ("input_tokens", {"intValue": "100"}),
            ("output_tokens", {"intValue": "20"}),
            ("cache_read_tokens", {"intValue": "30"}),
            ("cache_creation_tokens", {"intValue": "40"}),
            ("cost_usd_micros", {"intValue": "2500"}),
        )),
        ("claude_code.api_error", (
            ("attempt", {"intValue": "2"}),
            ("status_code", {"intValue": "429"}),
            ("duration_ms", {"stringValue": "NaN"}),
        )),
        ("codex.sse_event", (
            ("event.kind", {"stringValue": "response.completed"}),
            ("input_token_count", {"stringValue": "9007199254741000"}),
            ("cached_token_count", {"intValue": "9007199254740993"}),
            ("output_token_count", {"stringValue": "200"}),
            ("tool_token_count", {"stringValue": "9007199254741200"}),
        )),
        ("codex.sse_event", (
            ("event.kind", {"stringValue": "response.completed"}),
            ("error.message", {"stringValue": "synthetic-stream-diagnostic"}),
        )),
        ("codex.turn_cost", (
            ("usage.estimated_usd", {"stringValue": "0.123456789012345678"}),
            ("turn.interrupted", {"boolValue": True}),
        )),
        ("codex.api_request", (
            ("http.response.status_code", {"intValue": "500"}),
            ("attempt", {"intValue": "1"}),
        )),
        ("codex.websocket_request", (
            ("success", {"stringValue": "false"}),
            ("duration_ms", {"stringValue": "12.5"}),
        )),
    ):
        records.append({
            "timeUnixNano": timestamp,
            "eventName": "codex.tool_result" if event == "codex.api_request" else "source-location",
            "attributes": [
                {"key": "event.name", "value": {"stringValue": event}},
                {"key": "tool_name", "value": {"stringValue": tool}},
                *({"key": key, "value": value} for key, value in attributes),
            ],
        })
    _export(runtime_endpoints, otlp_bearer_token, records)
    headers = {"Authorization": f"Bearer {runtime_endpoints.bearer_token}"}
    selection = {"from": instant.isoformat(), "to": (instant + timedelta(microseconds=1)).isoformat()}
    with httpx2.Client(base_url=runtime_endpoints.api_base_url, headers=headers, timeout=10) as api:
        request, = wait_for_operations(api, "admin", selection | {
            "provider": "__unknown__", "model": "claude-sonnet-4-6",
        }, 1)
        assert request["kind"] == "umbod.model_request"
        summary = api.get("/api/admin/activity/summary", params=selection)
        assert summary.status_code == 200
        assert summary.json()["totals"]["tool_executions"] == 0
