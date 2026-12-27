import hashlib
import json
from dataclasses import replace
from functools import partial
from io import StringIO
from typing import Any

import pytest

from tests.mcp_telemetry_fixtures import RecordingApplicationMetricsRecorder
from tests.support import InMemoryMcpMetricsRecorder, sdk_provider as harness
from umbod.core.connectors.sdk.contracts import SdkFailureCode, SdkToolFailure
from umbod.logging import OpenTelemetryJsonFormatter
from umbod.mcp.logging import McpAuditRecorder, StdoutMcpAuditEventSink, StructuredMcpAuditFormatter
from umbod.mcp.logging.invocation.formatting import StructuredMcpToolInvocationLogFormatter
from umbod.mcp.logging.invocation.sink import InMemoryMcpToolInvocationLogSink
from umbod.mcp.settings import MCPAppSettings, MCPSettings
from umbod.mcp.signals import McpToolInvocationCompleted
from umbod.mcp.signals.events import McpToolInvocationFailed, McpToolInvocationFailureCategory
from umbod.mcp.telemetry.composition import create_configured_mcp_telemetry
from umbod.mcp.telemetry.dependencies import McpTelemetryDependencies


pytestmark = pytest.mark.asyncio


class Observation:
    def __init__(self) -> None:
        self.metrics = RecordingApplicationMetricsRecorder()
        self.logs = InMemoryMcpToolInvocationLogSink(StructuredMcpToolInvocationLogFormatter())
        self.stream = StringIO()

    def telemetry(self, settings: MCPAppSettings) -> McpTelemetryDependencies:
        configured = create_configured_mcp_telemetry(settings)
        audit = McpAuditRecorder(
            StdoutMcpAuditEventSink(StructuredMcpAuditFormatter(), self.stream),
            "test",
            application_failures=configured.application_failures,
        )
        return replace(configured, metrics_recorder=self.metrics, invocation_log_sink=self.logs, audit_recorder=audit)

    def verify(self, request: str, outcome: str, tools: set[str]) -> None:
        metrics = self.metrics.aggregation
        assert _counts(metrics, "umbod_mcp_tool_requests_total") == {(request, outcome): 1}
        assert _counts(metrics, "umbod_mcp_tool_invocations_total") == {(name, outcome): 1 for name in tools}
        records = self.logs.invocation_records()
        assert len(records) == 1 + len(tools)
        assert {
            (r.attributes["mcp.invocation.scope"], r.attributes["mcp.tool.name"], r.attributes["mcp.invocation.outcome"])
            for r in records
        } == {("request", request, outcome)} | {("connector", name, outcome) for name in tools}
        audit = _audit_records(self.stream)
        assert len(audit) == len(records)
        assert {(r["mcp.tool.name"], r["mcp.audit.outcome"]) for r in audit} == {
            (name, outcome) for name in tools | {request}
        }


@pytest.fixture
def observed(monkeypatch: pytest.MonkeyPatch) -> Observation:
    observation = Observation()
    monkeypatch.setattr(harness, "create_configured_mcp_telemetry", observation.telemetry)
    return observation


def _audit_records(stream: StringIO) -> list[dict[str, Any]]:
    return [
        record["attributes"]
        for line in stream.getvalue().splitlines()
        if (record := json.loads(line))["attributes"]["mcp.audit.activity_type"] == "tool_invocation"
    ]


def _counts(metrics: InMemoryMcpMetricsRecorder, metric_name: str) -> dict[tuple[str, str], float]:
    return {
        (sample.labels["tool_name"], sample.labels["outcome"]): sample.value
        for sample in metrics.metric_samples()
        if sample.name == metric_name and sample.value
    }


async def test_custom_receivers_are_isolated_and_extend_real_tool_execution(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, observed: Observation,
) -> None:
    received: list[McpToolInvocationCompleted] = []
    other_received: list[McpToolInvocationCompleted] = []

    def failing_action(event: McpToolInvocationCompleted) -> None:
        raise RuntimeError("private-receiver-detail")

    async with harness.session(monkeypatch, "exact", exposure="deferred") as session:
        signals = session.server.invocation_signals.invocation_completed
        signals.connect("test.failing_action", failing_action)
        signals.connect("test.notification", received.append)
        monkeypatch.setattr(harness, "create_configured_mcp_telemetry", create_configured_mcp_telemetry)
        async with harness.session(monkeypatch, "exact", exposure="deferred") as other:
            other.server.invocation_signals.invocation_completed.connect("test.notification", other_received.append)
            name = session.public_name("hallo_world")
            result = await session.client.call_tool("execute_tool", {"tool_name": name, "arguments": {}})

    assert not result.is_error
    assert {event.started.tool.tool_name for event in received} == {"execute_tool", name}
    assert len(received) == 2
    assert other_received == []
    observed.verify("execute_tool", "success", {name})
    failure_records = [record for record in caplog.records if record.msg == "Signal receiver failed"]
    assert len(failure_records) == 2
    serialized = [OpenTelemetryJsonFormatter("test").format(record) for record in failure_records]
    assert all(
        json.loads(payload)["attributes"]["receiver.name_hash"]
        == hashlib.sha256(b"test.failing_action").hexdigest()
        for payload in serialized
    )
    assert all(json.loads(payload)["attributes"]["receiver.name"] == "unrecognized" for payload in serialized)
    assert all("test.failing_action" not in payload for payload in serialized)
    assert all("private-receiver-detail" not in payload for payload in serialized)


@pytest.mark.parametrize("mode", ["deferred", "codemode"])
@pytest.mark.parametrize("outcome", ["success", "failure"])
async def test_gateway_observes_request_and_resolved_managed_operations_once(
    monkeypatch: pytest.MonkeyPatch, observed: Observation, mode: harness.Exposure, outcome: str,
) -> None:
    async with harness.session(monkeypatch, "all_tools", exposure=mode) as session:
        if outcome == "failure":
            session.guest.results["hallo_world"] = SdkToolFailure(SdkFailureCode.CONFLICT)
        operations = ["hallo_world"]
        if mode == "codemode":
            request = "execute_code"
            code = f"{session.code_name('hallo_world')}()\n{session.code_name('sibling')}()"
            if outcome == "success":
                operations.append("sibling")
            assert (await session.execute_code(code))["outcome"] == outcome
            outer, = (r for r in _audit_records(observed.stream) if r["mcp.tool.name"] == request)
            assert outer["mcp.code.hash"] == hashlib.sha256(code.encode()).hexdigest()
        else:
            request, arguments = harness.tool_call(session, "deferred", "hallo_world", {})
            result = await session.client.call_tool(request, arguments, raise_on_error=False)
            assert result.is_error == (outcome == "failure")
        assert session.guest.invocations == operations
        observed.verify(request, outcome, {session.public_name(op) for op in operations})
        for operation in operations:
            record, = (r for r in _audit_records(observed.stream) if r["mcp.tool.name"] == session.public_name(operation))
            assert record["mcp.connector.id"] == session.permission_id
            assert record["mcp.operation.name"] == operation


@pytest.mark.parametrize("code,outcome", [("if :", "failure"), ("while True:\n    pass", "timeout")])
async def test_code_failure_before_dispatch_records_only_request_failure(
    monkeypatch: pytest.MonkeyPatch, observed: Observation, code: str, outcome: str,
) -> None:
    monkeypatch.setattr(harness, "MCPSettings", partial(MCPSettings, connector_code_execution_timeout_seconds=0.1))
    async with harness.session(monkeypatch, "exact", exposure="codemode") as session:
        result = await session.execute_code(code)
        assert result["outcome"] == outcome
        assert result["nested_calls"] == []
        assert not session.guest.invocations
        observed.verify("execute_code", "failure", set())
        record, = _audit_records(observed.stream)
        assert record["mcp.code.hash"] == hashlib.sha256(code.encode()).hexdigest()


async def test_denied_approval_is_observed_without_leaking_arguments_or_preparing_source(
    monkeypatch: pytest.MonkeyPatch, observed: Observation,
) -> None:
    async with harness.session(monkeypatch, "all_tools", "agent") as session:
        operation = "read-item"
        await harness.set_policy(session, operation, "ask", 0)
        events: list[McpToolInvocationCompleted] = []
        session.server.invocation_signals.invocation_completed.connect("test.denial", events.append)
        result = await session.client.session.call_tool(
            session.public_name(operation), {"item-value": "private-canary"}, allow_input_required=True,
        )
        assert result.is_error
        assert not session.guest.prepared_sources
        assert not session.guest.invocations
        event, = events
        assert isinstance(event, McpToolInvocationFailed)
        assert event.failure_category == McpToolInvocationFailureCategory.AUTHORIZATION
        assert "private-canary" not in repr(event) + repr(result) + observed.stream.getvalue() + repr(observed.logs.invocation_records())


@pytest.mark.parametrize("operation", ["missing", "sibling"])
async def test_unknown_or_ungranted_name_records_failure_without_dispatch(
    monkeypatch: pytest.MonkeyPatch, observed: Observation, operation: str,
) -> None:
    async with harness.session(monkeypatch, "exact", exposure="deferred") as session:
        request, arguments = harness.tool_call(session, "deferred", operation, {})
        result = await session.client.call_tool(request, arguments, raise_on_error=False)
        assert result.is_error
        assert "Unknown tool" in repr(result)
        assert not session.guest.prepared_sources
        observed.verify(request, "failure", set())


@pytest.mark.parametrize("mode,execute_name,version,search_tag", [
    ("deferred", "execute_tool", "1.0.0", "deferred"),
    ("codemode", "execute_code", "2.0.0", "gateway"),
])
async def test_search_is_observed_and_registration_preserves_metadata(
    monkeypatch: pytest.MonkeyPatch, observed: Observation,
    mode: harness.Exposure, execute_name: str, version: str, search_tag: str,
) -> None:
    async with harness.session(monkeypatch, "exact", exposure=mode) as session:
        tools = {name: await session.server.get_tool(name) for name in (execute_name, "search_tools")}
        assert tools[execute_name].tags == {"connectors", mode}
        assert tools[execute_name].meta == {"version": version}
        assert tools["search_tools"].tags == {"connectors", search_tag}
        assert tools["search_tools"].meta == {"version": "1.0.0"}
        result = await session.client.call_tool("search_tools", {"query": "hallo"})
        assert not result.is_error
        observed.verify("search_tools", "success", set())
