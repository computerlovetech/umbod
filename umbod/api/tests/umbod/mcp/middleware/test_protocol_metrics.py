import asyncio
from collections.abc import Sequence

import mcp.types as mt
import pytest
from fastmcp import Client, FastMCP
from fastmcp.server.middleware.middleware import MiddlewareContext
from fastmcp.tools import FunctionTool
from fastmcp.tools.base import Tool

from umbod.logging import create_application_failure_signal
from umbod.mcp.metrics import (
    CompletedProtocolRequest,
    ProtocolMethod,
    ProtocolOutcome,
    SuccessfulToolsList,
)
from umbod.mcp.metrics import McpProtocolMetricsRecorder
from umbod.mcp.middleware.protocol_metrics import McpProtocolMetricsMiddleware


class RecordingMetrics:
    def __init__(self, failing: bool = False) -> None:
        self.requests: list[CompletedProtocolRequest] = []
        self.lists: list[SuccessfulToolsList] = []
        self.failing = failing

    def record_protocol_request(self, observation: CompletedProtocolRequest) -> None:
        self.requests.append(observation)
        if self.failing:
            raise RuntimeError("metrics unavailable")

    def record_tools_list(self, observation: SuccessfulToolsList) -> None:
        self.lists.append(observation)
        if self.failing:
            raise RuntimeError("metrics unavailable")


class ManualClock:
    def __init__(self) -> None:
        self.now = 10.0

    def __call__(self) -> float:
        return self.now


def named_tool() -> str:
    return "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("method, outcome, tool_count", [
    *((method, outcome, 0) for method in ProtocolMethod for outcome in ProtocolOutcome),
    (ProtocolMethod.LIST_TOOLS, ProtocolOutcome.SUCCESS, 2),
])
@pytest.mark.parametrize("failing", [False, True])
async def test_protocol_metrics_preserve_full_request_outcome(
    method: ProtocolMethod,
    outcome: ProtocolOutcome,
    failing: bool,
    tool_count: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = RecordingMetrics(failing)
    port: McpProtocolMetricsRecorder = recorder
    clock = ManualClock()
    middleware = McpProtocolMetricsMiddleware(port, clock, create_application_failure_signal())
    failure = RuntimeError("request failed")
    cancellation = asyncio.CancelledError()
    tools: Sequence[Tool] = tuple(
        FunctionTool.from_function(named_tool) for _ in range(tool_count)
    )

    async def finish() -> None:
        assert recorder.requests == []
        clock.now += 0.25
        await asyncio.sleep(0)
        clock.now += 0.5
        if outcome == ProtocolOutcome.ERROR:
            raise failure
        if outcome == ProtocolOutcome.CANCELLED:
            raise cancellation

    async def initialize(
        context: MiddlewareContext[mt.InitializeRequest],
    ) -> None:
        await finish()

    async def list_tools(
        context: MiddlewareContext[mt.ListToolsRequest],
    ) -> Sequence[Tool]:
        await finish()
        return tools

    async def invoke() -> object:
        if method == ProtocolMethod.INITIALIZE:
            return await middleware.on_initialize(
                MiddlewareContext(message=mt.InitializeRequest(params=mt.InitializeRequestParams(
                    protocolVersion="2025-06-18", capabilities=mt.ClientCapabilities(),
                    clientInfo=mt.Implementation(name="private-client", version="1"),
                )), method=method.value), initialize,
            )
        return await middleware.on_list_tools(
            MiddlewareContext(message=mt.ListToolsRequest(), method=method.value), list_tools,
        )

    if outcome == ProtocolOutcome.SUCCESS:
        result = await invoke()
        assert result is (None if method == ProtocolMethod.INITIALIZE else tools)
    else:
        expected = failure if outcome == ProtocolOutcome.ERROR else cancellation
        with pytest.raises(type(expected)) as raised:
            await invoke()
        assert raised.value is expected

    assert recorder.requests == [CompletedProtocolRequest(
        method=method, outcome=outcome, duration_seconds=0.75,
    )]
    assert recorder.lists == (
        [SuccessfulToolsList(tool_count=tool_count)]
        if method == ProtocolMethod.LIST_TOOLS and outcome == ProtocolOutcome.SUCCESS else []
    )
    expected_diagnostics: list[str] = []
    if failing:
        expected_diagnostics.append("MCP protocol metrics recording failed")
        if recorder.lists:
            expected_diagnostics.append("MCP tool list metrics recording failed")
    assert caplog.messages == expected_diagnostics
    assert "metrics unavailable" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", tuple(ProtocolOutcome))
async def test_start_clock_failure_does_not_change_list_tools_outcome(
    outcome: ProtocolOutcome, caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = RecordingMetrics()
    original_error = RuntimeError("request failed")
    cancellation = asyncio.CancelledError()
    tools: Sequence[Tool] = (FunctionTool.from_function(named_tool),)

    def unavailable_clock() -> float:
        raise OSError("private clock details")

    async def list_tools(
        context: MiddlewareContext[mt.ListToolsRequest],
    ) -> Sequence[Tool]:
        if outcome == ProtocolOutcome.ERROR:
            raise original_error
        if outcome == ProtocolOutcome.CANCELLED:
            raise cancellation
        return tools

    middleware = McpProtocolMetricsMiddleware(recorder, unavailable_clock, create_application_failure_signal())
    context = MiddlewareContext(message=mt.ListToolsRequest(), method=ProtocolMethod.LIST_TOOLS.value)
    if outcome == ProtocolOutcome.SUCCESS:
        assert await middleware.on_list_tools(context, list_tools) is tools
        assert recorder.lists == [SuccessfulToolsList(tool_count=1)]
    else:
        expected = original_error if outcome == ProtocolOutcome.ERROR else cancellation
        with pytest.raises(type(expected)) as raised:
            await middleware.on_list_tools(context, list_tools)
        assert raised.value is expected
        assert raised.value.__context__ is None
        assert recorder.lists == []

    assert recorder.requests == []
    assert caplog.messages == ["MCP protocol metrics clock failed"]
    assert "private clock details" not in caplog.text


@pytest.mark.asyncio
async def test_non_returning_list_tools_is_never_recorded_as_success() -> None:
    class RequestAborted(BaseException):
        pass

    recorder = RecordingMetrics(failing=True)
    middleware = McpProtocolMetricsMiddleware(recorder, ManualClock(), create_application_failure_signal())
    original_error = RequestAborted("private request details")

    async def list_tools(
        context: MiddlewareContext[mt.ListToolsRequest],
    ) -> Sequence[Tool]:
        raise original_error

    with pytest.raises(RequestAborted) as failure:
        await middleware.on_list_tools(
            MiddlewareContext(message=mt.ListToolsRequest(), method=ProtocolMethod.LIST_TOOLS.value),
            list_tools,
        )

    assert failure.value is original_error
    assert [request.outcome for request in recorder.requests] == [ProtocolOutcome.ERROR]
    assert recorder.lists == []


@pytest.mark.asyncio
async def test_real_mcp_client_records_initialize_and_listing_without_tool_identity_labels() -> None:
    recorder = RecordingMetrics()
    port: McpProtocolMetricsRecorder = recorder
    server = FastMCP("protocol-observations", middleware=[McpProtocolMetricsMiddleware(port, ManualClock(), create_application_failure_signal())])
    server.add_tool(FunctionTool.from_function(named_tool))
    async with Client(server, mode="legacy") as client:
        assert [tool.name for tool in await client.list_tools()] == ["named_tool"]
    assert {request.method for request in recorder.requests} == set(ProtocolMethod)
    assert all(request.outcome == ProtocolOutcome.SUCCESS for request in recorder.requests)
    assert recorder.lists == [SuccessfulToolsList(tool_count=1)]
