from __future__ import annotations

import time

from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind, CorrelatedFailureContext, report_application_failure
from umbod.core.signals import SignalPublisher
from umbod.mcp.logging.audit.discovery import create_discovery_signal
from umbod.mcp.logging.audit.event import (
    McpAuditActivityType,
    McpAuditCorrelation,
    McpAuditDenied,
    McpAuditEvent,
    McpAuditEventSink,
    McpAuditFailure,
    McpAuditFailureCategory,
    McpAuditResult,
    McpAuditSuccess,
    McpAuditTargetState,
    McpServerAuditTarget,
    McpToolAuditTarget,
)
from umbod.mcp.logging.audit.identity import McpAuditIdentity
from umbod.mcp.logging.audit.sink import create_default_mcp_audit_event_sink
from umbod.mcp.signals.events import McpToolIdentity



class McpAuditRecorder:
    def __init__(self, sink: McpAuditEventSink, server_name: str, application_failures: SignalPublisher[ApplicationFailure]) -> None:
        self._application_failures = application_failures
        self.discovery = create_discovery_signal(application_failures)
        self._sink = sink
        self._server_name = server_name

    @property
    def server_name(self) -> str:
        return self._server_name

    def tool_target(self, tool: McpToolIdentity) -> McpAuditTargetState:
        return McpToolAuditTarget(
            server_name=self._server_name,
            tool_name=tool.tool_name,
            attributes=_present_metadata(
                connector_id=tool.connector_id,
                connector_name=tool.connector_name or tool.connector_id,
                operation_name=tool.operation_name,
            ),
        )

    def record_client_connection(
        self, identity: McpAuditIdentity, correlation: McpAuditCorrelation
    ) -> None:
        self._record(
            McpAuditActivityType.CLIENT_CONNECTION,
            identity,
            self._server_target(),
            McpAuditSuccess(),
            correlation,
            time.time_ns(),
        )

    def record_tool_discovery(
        self, identity: McpAuditIdentity, correlation: McpAuditCorrelation
    ) -> None:
        self._record(
            McpAuditActivityType.TOOL_DISCOVERY,
            identity,
            self._server_target(),
            McpAuditSuccess(),
            correlation,
            time.time_ns(),
        )

    def code_execution_target(self, code_hash: str) -> McpAuditTargetState:
        return McpToolAuditTarget(
            server_name=self._server_name,
            tool_name="execute_code",
            attributes={"code_hash": code_hash},
        )

    def record_tool_invocation_denied(
        self,
        identity: McpAuditIdentity,
        target: McpAuditTargetState,
        correlation: McpAuditCorrelation,
    ) -> None:
        self._record(
            McpAuditActivityType.TOOL_INVOCATION,
            identity,
            target,
            McpAuditDenied(McpAuditFailureCategory.AUTHORIZATION),
            correlation,
            time.time_ns(),
        )

    def record_tool_invocation(
        self,
        identity: McpAuditIdentity,
        target: McpAuditTargetState,
        result: McpAuditSuccess | McpAuditFailure,
        correlation: McpAuditCorrelation,
        occurred_at_unix_nano: int,
    ) -> None:
        self._record(
            McpAuditActivityType.TOOL_INVOCATION,
            identity,
            target,
            result,
            correlation,
            occurred_at_unix_nano,
        )

    def _server_target(self) -> McpAuditTargetState:
        return McpServerAuditTarget(server_name=self._server_name)

    def _record(
        self,
        activity_type: McpAuditActivityType,
        identity: McpAuditIdentity,
        target: McpAuditTargetState,
        result: McpAuditResult,
        correlation: McpAuditCorrelation,
        occurred_at_unix_nano: int,
    ) -> None:
        event = McpAuditEvent(
            activity_type=activity_type,
            actor=identity.actor,
            client=identity.client,
            target=target,
            result=result,
            occurred_at_unix_nano=occurred_at_unix_nano,
            correlation=correlation,
        )
        self._deliver_best_effort(event)

    def _deliver_best_effort(self, event: McpAuditEvent) -> None:
        try:
            self._sink.record_mcp_activity(event)
        except Exception as error:
            report_application_failure(
                self._application_failures,
                ApplicationFailureKind.AUDIT_SINK,
                error,
                CorrelatedFailureContext(event.correlation.trace_id, event.correlation.span_id),
            )


def _present_metadata(**values: str | None) -> dict[str, str]:
    return {key: value for key, value in values.items() if value is not None}


def create_default_mcp_audit_recorder(server_name: str, application_failures: SignalPublisher[ApplicationFailure]) -> McpAuditRecorder:
    return McpAuditRecorder(create_default_mcp_audit_event_sink(), server_name, application_failures)
