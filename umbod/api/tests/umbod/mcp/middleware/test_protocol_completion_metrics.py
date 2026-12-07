import asyncio

import mcp.types as mt
import pytest
from fastmcp.server.middleware.middleware import MiddlewareContext

from tests.mcp_telemetry_fixtures import RecordingApplicationMetricsRecorder
from umbod.core.diagnostics import ApplicationFailure
from umbod.logging import create_application_failure_signal
from umbod.mcp.metrics import ProtocolMethod, ProtocolOutcome
from umbod.mcp.middleware.protocol_metrics import McpProtocolMetricsMiddleware


class _FailingDiagnostics:
    def send(self, event: ApplicationFailure) -> None:
        raise RuntimeError("private publisher details")


@pytest.mark.asyncio
@pytest.mark.parametrize("publisher_fails", [False, True])
@pytest.mark.parametrize("outcome", tuple(ProtocolOutcome))
@pytest.mark.parametrize("completion_time", [
    pytest.param(OSError, id="clock-failure"),
    pytest.param(9.0, id="negative-duration"),
])
async def test_failed_completion_timing_preserves_initialize_outcome(
    outcome: ProtocolOutcome,
    publisher_fails: bool,
    completion_time: float | type[OSError],
    caplog: pytest.LogCaptureFixture,
) -> None:
    recorder = RecordingApplicationMetricsRecorder()
    timestamps = iter((10.0, completion_time))
    request_error = ValueError("private request details")
    cancellation = asyncio.CancelledError("private cancellation details")

    def clock() -> float:
        timestamp = next(timestamps)
        if isinstance(timestamp, float):
            return timestamp
        raise timestamp("private clock details")

    async def initialize(context: MiddlewareContext[mt.InitializeRequest]) -> None:
        if outcome == ProtocolOutcome.ERROR:
            raise request_error
        if outcome == ProtocolOutcome.CANCELLED:
            raise cancellation

    diagnostics = _FailingDiagnostics() if publisher_fails else create_application_failure_signal()
    middleware = McpProtocolMetricsMiddleware(recorder, clock, diagnostics)
    context = MiddlewareContext(
        message=mt.InitializeRequest(params=mt.InitializeRequestParams(
            protocolVersion="2025-06-18",
            capabilities=mt.ClientCapabilities(),
            clientInfo=mt.Implementation(name="private client", version="1"),
        )),
        method=ProtocolMethod.INITIALIZE.value,
    )

    if outcome == ProtocolOutcome.SUCCESS:
        assert await middleware.on_initialize(context, initialize) is None
    else:
        expected = request_error if outcome == ProtocolOutcome.ERROR else cancellation
        with pytest.raises(type(expected)) as raised:
            await middleware.on_initialize(context, initialize)
        assert raised.value is expected
        assert raised.value.__context__ is None

    assert recorder.protocol_requests == []
    if publisher_fails:
        assert caplog.messages == []
    else:
        assert caplog.messages == ["MCP protocol metrics recording failed"]
        assert caplog.records[0].exc_info is None
    assert "private" not in caplog.text
