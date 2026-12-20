from __future__ import annotations

import hashlib
import time

from collections.abc import Sequence

import mcp.types as mt
from opentelemetry.trace import Span, StatusCode

from fastmcp.exceptions import AuthorizationError, ValidationError
from fastmcp.server.middleware.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools.base import Tool, ToolResult

from umbod.tracing import operation_span
from umbod.mcp.connector_setup_contracts import private_configuration_call
from umbod.mcp.signals.context import capture_mcp_correlation
from umbod.mcp.logging import McpAuditIdentitySource
from umbod.mcp.signals import (
    McpInvocationActor,
    McpInvocationContext,
    McpToolIdentity,
    set_mcp_invocation_context,
    reset_mcp_invocation_context,
    current_mcp_invocation_context,
)
from umbod.mcp.logging.audit.discovery import ClientInitialized, ToolsListed
from umbod.mcp.logging.audit.event import (
    McpAuditFailure,
    McpAuditFailureCategory,
    McpAuditSuccess,
)
from umbod.mcp.logging.audit.recorder import McpAuditRecorder


class McpAuditMiddleware(Middleware):
    def __init__(
        self,
        recorder: McpAuditRecorder,
        identity_source: McpAuditIdentitySource,
        exposure_mode: str,
        *,
        sensitive_tool_names: frozenset[str],
        administrator_tools_enabled: bool,
    ) -> None:
        self._recorder = recorder
        self._identity_source = identity_source
        self._sensitive_tool_names = sensitive_tool_names
        self._administrator_tools_enabled = administrator_tools_enabled
        self._exposure_mode = exposure_mode if exposure_mode in {"direct", "provider", "deferred", "codemode"} else "other"

    async def on_initialize(
        self,
        context: MiddlewareContext[mt.InitializeRequest],
        call_next: CallNext[mt.InitializeRequest, mt.InitializeResult | None],
    ) -> mt.InitializeResult | None:
        with operation_span("mcp.initialize"):
            result = await call_next(context)
            identity = self._identity_source.identity_from_request(context.fastmcp_context)
            self._recorder.record_client_connection(identity, capture_mcp_correlation())
            self._recorder.discovery.send(ClientInitialized(
                exposure_mode=self._exposure_mode,
                authenticated=identity.actor.authenticated_user_id is not None,
                session_present="session_id" in identity.client.attributes,
            ))
            return result

    async def on_list_tools(
        self,
        context: MiddlewareContext[mt.ListToolsRequest],
        call_next: CallNext[mt.ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        with operation_span("mcp.list_tools"):
            result = await call_next(context)
            identity = self._identity_source.identity_from_request(context.fastmcp_context)
            self._recorder.record_tool_discovery(identity, capture_mcp_correlation())
            self._recorder.discovery.send(ToolsListed(
                exposure_mode=self._exposure_mode,
                authenticated=identity.actor.authenticated_user_id is not None,
                session_present="session_id" in identity.client.attributes,
                tool_count=len(result),
            ))
            return result

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        with operation_span("mcp.call_tool") as span:
            return await self._call_tool(context, call_next, span)

    async def _call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
        span: Span,
    ) -> ToolResult:
        correlation = capture_mcp_correlation()
        private = context.message.name in self._sensitive_tool_names or (
            self._administrator_tools_enabled and private_configuration_call(context.message.name, context.message.arguments or {})
        )
        token = set_mcp_invocation_context(
            McpInvocationContext(
                actor=McpInvocationActor() if private else self._identity_source.invocation_actor(context.fastmcp_context),
                correlation=correlation,
                server_name=self._recorder.server_name,
            )
        )
        try:
            result = await call_next(context)
            failed = result.is_error or (context.message.name == "execute_code" and _code_execution_failed(result))
            if failed:
                span.set_status(StatusCode.ERROR)
            if context.message.name in {"search_tools", "execute_tool", "execute_code"}:
                target = self._recorder.tool_target(_tool_identity(context.message))
                audit_result = (
                    McpAuditFailure(_request_failure_category())
                    if failed else McpAuditSuccess()
                )
                if context.message.name == "execute_code":
                    target = self._recorder.code_execution_target(_code_hash(context.message))
                self._recorder.record_tool_invocation(
                    self._identity_source.identity_from_request(context.fastmcp_context),
                    target,
                    audit_result,
                    correlation,
                    time.time_ns(),
                )
            return result
        except AuthorizationError:
            if private:
                raise
            self._recorder.record_tool_invocation_denied(
                self._identity_source.identity_from_request(context.fastmcp_context),
                self._recorder.tool_target(_tool_identity(context.message)),
                correlation,
            )
            raise
        except Exception as error:
            if context.message.name in {"search_tools", "execute_tool", "execute_code"}:
                target = (
                    self._recorder.code_execution_target(_code_hash(context.message))
                    if context.message.name == "execute_code"
                    else self._recorder.tool_target(_tool_identity(context.message))
                )
                self._recorder.record_tool_invocation(
                    self._identity_source.identity_from_request(context.fastmcp_context),
                    target,
                    McpAuditFailure(
                        McpAuditFailureCategory.VALIDATION
                        if isinstance(error, ValidationError)
                        else McpAuditFailureCategory.UNEXPECTED_ERROR
                    ),
                    correlation,
                    time.time_ns(),
                )
            raise
        finally:
            reset_mcp_invocation_context(token)


def _request_failure_category() -> McpAuditFailureCategory:
    context = current_mcp_invocation_context()
    if context is None:
        return McpAuditFailureCategory.TOOL_ERROR
    return McpAuditFailureCategory(context.failures.category.value)


def _tool_identity(message: mt.CallToolRequestParams) -> McpToolIdentity:
    return McpToolIdentity(tool_name=message.name, connector_id=None, operation_name=None)


def _code_hash(message: mt.CallToolRequestParams) -> str:
    arguments = message.arguments or {}
    code = arguments.get("code", "")
    encoded_code = code.encode("utf-8") if isinstance(code, str) else b""
    return hashlib.sha256(encoded_code).hexdigest()


def _code_execution_failed(result: ToolResult) -> bool:
    structured_content = result.structured_content or {}
    return structured_content.get("outcome") != "success"
