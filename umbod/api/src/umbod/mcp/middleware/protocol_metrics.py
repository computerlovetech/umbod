import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager

import mcp.types as mt
from fastmcp.server.middleware.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.base import Tool

from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, NoFailureContext, report_optional_application_failure
from umbod.core.signals import SignalPublisher
from umbod.mcp.metrics.protocol_models import (
    CompletedProtocolRequest,
    ProtocolMethod,
    ProtocolOutcome,
    SuccessfulToolsList,
)
from umbod.mcp.metrics.protocol_recorder import McpProtocolMetricsRecorder


class McpProtocolMetricsMiddleware(Middleware):
    def __init__(
        self,
        recorder: McpProtocolMetricsRecorder,
        clock: Callable[[], float],
        application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        self._recorder = recorder
        self._clock = clock
        self._application_failures = application_failures

    async def on_initialize(
        self,
        context: MiddlewareContext[mt.InitializeRequest],
        call_next: CallNext[mt.InitializeRequest, mt.InitializeResult | None],
    ) -> mt.InitializeResult | None:
        async with self._request(ProtocolMethod.INITIALIZE):
            return await call_next(context)

    async def on_list_tools(
        self,
        context: MiddlewareContext[mt.ListToolsRequest],
        call_next: CallNext[mt.ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        async with self._request(ProtocolMethod.LIST_TOOLS):
            result = await call_next(context)
        try:
            self._recorder.record_tools_list(SuccessfulToolsList(tool_count=len(result)))
        except Exception as error:
            self._report_failure(ApplicationFailureKind.MCP_PROTOCOL_METRICS_TOOL_LIST, error)
        return result

    @asynccontextmanager
    async def _request(self, method: ProtocolMethod) -> AsyncIterator[None]:
        try:
            started = self._clock()
        except Exception as error:
            self._report_failure(ApplicationFailureKind.MCP_PROTOCOL_METRICS_CLOCK, error)
        else:
            async with self._timed_request(method, started):
                yield
            return
        yield

    @asynccontextmanager
    async def _timed_request(
        self, method: ProtocolMethod, started: float,
    ) -> AsyncIterator[None]:
        outcome = ProtocolOutcome.ERROR
        try:
            yield
            outcome = ProtocolOutcome.SUCCESS
        except asyncio.CancelledError:
            outcome = ProtocolOutcome.CANCELLED
            raise
        finally:
            try:
                observation = CompletedProtocolRequest(
                    method=method,
                    outcome=outcome,
                    duration_seconds=self._clock() - started,
                )
                self._recorder.record_protocol_request(observation)
            except Exception as error:
                self._report_failure(ApplicationFailureKind.MCP_PROTOCOL_METRICS_REQUEST, error)

    def _report_failure(self, kind: ApplicationFailureKind, error: Exception) -> None:
        report_optional_application_failure(self._application_failures, kind, error, NoFailureContext())
