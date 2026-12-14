from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from uuid import uuid4

from umbod.http_metadata import current_http_request_id
from umbod.tracing import current_trace

from umbod.mcp.signals.events import McpInvocationActor, McpInvocationCorrelation, McpToolInvocationFailureCategory


_FAILURE_PRIORITY = {
    McpToolInvocationFailureCategory.TOOL_ERROR: 0,
    McpToolInvocationFailureCategory.AUTHORIZATION: 1,
    McpToolInvocationFailureCategory.VALIDATION: 2,
    McpToolInvocationFailureCategory.CONNECTOR_ERROR: 3,
    McpToolInvocationFailureCategory.UNEXPECTED_ERROR: 4,
}


class McpInvocationFailureTracker:
    def __init__(self) -> None:
        self._categories: set[McpToolInvocationFailureCategory] = set()

    def record(self, category: McpToolInvocationFailureCategory) -> None:
        self._categories.add(category)

    @property
    def category(self) -> McpToolInvocationFailureCategory:
        return max(self._categories, key=_FAILURE_PRIORITY.__getitem__, default=McpToolInvocationFailureCategory.TOOL_ERROR)


@dataclass(frozen=True)
class McpInvocationContext:
    actor: McpInvocationActor
    correlation: McpInvocationCorrelation
    server_name: str
    failures: McpInvocationFailureTracker = field(default_factory=McpInvocationFailureTracker)


@dataclass(slots=True)
class _InvocationScope:
    context: McpInvocationContext
    active: bool


_mcp_invocation_context: ContextVar[_InvocationScope | None] = ContextVar(
    "mcp_invocation_context", default=None
)


def set_mcp_invocation_context(context: McpInvocationContext) -> Token[_InvocationScope | None]:
    return _mcp_invocation_context.set(_InvocationScope(context, active=True))


def reset_mcp_invocation_context(token: Token[_InvocationScope | None]) -> None:
    scope = _mcp_invocation_context.get()
    _mcp_invocation_context.reset(token)
    if scope is not None:
        scope.active = False


def current_mcp_invocation_context() -> McpInvocationContext | None:
    scope = _mcp_invocation_context.get()
    return scope.context if scope is not None and scope.active else None


def capture_mcp_correlation() -> McpInvocationCorrelation:
    trace = current_trace()
    if trace is not None:
        return McpInvocationCorrelation(trace.trace_id, trace.span_id, current_http_request_id())
    context = current_mcp_invocation_context()
    if context is not None:
        return context.correlation
    return McpInvocationCorrelation(trace_id=uuid4().hex)
