from __future__ import annotations

from enum import StrEnum
from hashlib import sha256
from typing import Mapping, Protocol, Self

from umbod.core.invocation.failure_evidence import InvocationExceptionEvidence
from umbod.core.invocation.diagnostics import DownstreamHttpResponse, InvocationFailureDiagnostic
from umbod.logging import LogSeverity, StructuredAttributeValue, StructuredLogRecord
from umbod.mcp.signals.events import (
    McpToolInvocationFailed,
    McpToolInvocationFailureCategory,
    McpToolInvocationEvent,
    McpToolInvocationOutcome,
)


class McpToolInvocationLogAttribute(StrEnum):
    INTERACTION_TYPE = "mcp.interaction.type"
    TOOL_NAME = "mcp.tool.name"
    CONNECTOR_ID = "mcp.connector.id"
    CONNECTOR_NAME = "mcp.connector.name"
    OPERATION_NAME = "mcp.operation.name"
    INVOCATION_SCOPE = "mcp.invocation.scope"
    INVOCATION_OUTCOME = "mcp.invocation.outcome"
    INVOCATION_DURATION_MS = "mcp.invocation.duration_ms"
    FAILURE_CATEGORY = "mcp.failure.category"
    FAILURE_ORIGIN = "mcp.failure.origin"
    FAILURE_STAGE = "mcp.failure.stage"
    FAILURE_REASON = "mcp.failure.reason"
    EXECUTION_MODE = "mcp.execution_mode"
    ENDUSER_ID = "enduser.id"
    CLIENT_ID = "mcp.client.id"
    SESSION_ID_HASH = "mcp.session.id_hash"


class McpToolInvocationLogFormatter(Protocol):
    def format_invocation_completed(
        self, event: McpToolInvocationEvent
    ) -> StructuredLogRecord: ...


class StructuredMcpToolInvocationLogFormatter:
    def format_invocation_completed(self, event: McpToolInvocationEvent) -> StructuredLogRecord:
        return assemble_invocation_log_record(event, map_invocation_attributes(event))


def map_invocation_attributes(
    event: McpToolInvocationEvent,
) -> dict[str, StructuredAttributeValue]:
    builder = _InvocationLogAttributesBuilder(event)
    optional_attributes = (
        (McpToolInvocationLogAttribute.CONNECTOR_ID, event.started.tool.connector_id),
        (
            McpToolInvocationLogAttribute.CONNECTOR_NAME,
            event.started.tool.connector_name or event.started.tool.connector_id,
        ),
        (McpToolInvocationLogAttribute.OPERATION_NAME, event.started.tool.operation_name),
        (McpToolInvocationLogAttribute.ENDUSER_ID, event.started.actor.authenticated_user_id),
        (McpToolInvocationLogAttribute.CLIENT_ID, event.started.actor.agent_client_id),
    )
    for key, value in optional_attributes:
        if value is not None:
            builder.with_attribute(key, value)
    session_id = event.started.actor.session_id
    if session_id is not None:
        builder.with_attribute(McpToolInvocationLogAttribute.SESSION_ID_HASH, sha256(session_id.encode()).hexdigest())
    return builder.with_failure(event).build()


def assemble_invocation_log_record(
    event: McpToolInvocationEvent,
    attributes: Mapping[str, StructuredAttributeValue],
) -> StructuredLogRecord:
    correlation = event.started.correlation
    return StructuredLogRecord(
        body="mcp tool invocation completed",
        severity=_severity_for(event),
        event_name="mcp.invocation.completed",
        attributes=attributes,
        trace_id=correlation.trace_id if correlation is not None else None,
        span_id=correlation.span_id if correlation is not None else None,
        request_id=correlation.request_id if correlation is not None else None,
    )


class _InvocationLogAttributesBuilder:
    def __init__(self, event: McpToolInvocationEvent) -> None:
        self._attributes: dict[str, StructuredAttributeValue] = {
            McpToolInvocationLogAttribute.INTERACTION_TYPE: _enum_value(
                event.started.interaction_type
            ),
            McpToolInvocationLogAttribute.TOOL_NAME: event.started.tool.tool_name,
            McpToolInvocationLogAttribute.INVOCATION_SCOPE: "connector" if event.started.tool.connector_id is not None else "request",
            McpToolInvocationLogAttribute.INVOCATION_OUTCOME: _enum_value(event.outcome),
            McpToolInvocationLogAttribute.INVOCATION_DURATION_MS: event.duration_ms,
        }

    def with_attribute(
        self, key: McpToolInvocationLogAttribute, value: StructuredAttributeValue
    ) -> Self:
        self._attributes[key] = value
        return self

    def with_failure(self, event: McpToolInvocationEvent) -> Self:
        if isinstance(event, McpToolInvocationFailed):
            self._attributes[McpToolInvocationLogAttribute.FAILURE_CATEGORY] = _enum_value(
                event.failure_category
            )
            if event.evidence is not None:
                self._attributes[McpToolInvocationLogAttribute.FAILURE_ORIGIN] = event.evidence.origin.value
                if isinstance(event.evidence, InvocationExceptionEvidence):
                    self._attributes["exception.type"] = event.evidence.exception_type
                    self._attributes["exception.stacktrace"] = event.evidence.stacktrace
            if isinstance(event.diagnostic, InvocationFailureDiagnostic):
                self._attributes[McpToolInvocationLogAttribute.FAILURE_STAGE] = event.diagnostic.stage
                self._attributes[McpToolInvocationLogAttribute.FAILURE_REASON] = event.diagnostic.reason
                self._attributes[McpToolInvocationLogAttribute.EXECUTION_MODE] = event.diagnostic.execution_mode
                response = event.diagnostic.downstream_response
                self._attributes["mcp.downstream.response_received"] = isinstance(response, DownstreamHttpResponse)
                if isinstance(response, DownstreamHttpResponse):
                    self._attributes["mcp.downstream.http.status_code"] = response.status_code
        return self

    def build(self) -> dict[str, StructuredAttributeValue]:
        return self._attributes


def _enum_value(value: StrEnum) -> str:
    return str(value.value)


def _severity_for(event: McpToolInvocationEvent) -> LogSeverity:
    if isinstance(event, McpToolInvocationFailed) and event.failure_category in {
        McpToolInvocationFailureCategory.AUTHORIZATION,
        McpToolInvocationFailureCategory.VALIDATION,
        McpToolInvocationFailureCategory.TOOL_ERROR,
    }:
        return LogSeverity.WARNING
    if event.outcome == McpToolInvocationOutcome.FAILURE:
        return LogSeverity.ERROR
    return LogSeverity.INFO
