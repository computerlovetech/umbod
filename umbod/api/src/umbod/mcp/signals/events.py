from __future__ import annotations

from dataclasses import dataclass, field

from umbod.core.usage.models import UnavailableUsageOwner, UsageOwnership, UsageToolTarget, UnavailableUsageToolTarget

from umbod.core.invocation.diagnostics import InvocationFailureDiagnostic, NoInvocationFailureDiagnostic
from umbod.core.invocation.failure_evidence import InvocationFailureEvidence
from enum import StrEnum
from functools import partial
from typing import Literal, Protocol


class McpInteractionType(StrEnum):
    TOOL_INVOCATION = "tool_invocation"


class McpToolInvocationOutcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"


class McpToolInvocationFailureCategory(StrEnum):
    VALIDATION = "validation"
    AUTHORIZATION = "authorization"
    TOOL_ERROR = "tool_error"
    CONNECTOR_ERROR = "connector_error"
    UNEXPECTED_ERROR = "unexpected_error"


@dataclass(frozen=True)
class McpToolIdentity:
    tool_name: str
    connector_id: str | None
    operation_name: str | None
    connector_name: str | None = None
    usage_target: UsageToolTarget = field(
        default_factory=partial(UnavailableUsageToolTarget, kind="unavailable"),
    )


@dataclass(frozen=True)
class McpInvocationActor:
    authenticated_user_id: str | None = None
    agent_client_id: str | None = None
    session_id: str | None = None
    usage_owner: UsageOwnership = field(
        default_factory=partial(UnavailableUsageOwner, kind="unavailable"),
    )


@dataclass(frozen=True, kw_only=True)
class McpManagedInvocationActor(McpInvocationActor):
    target_kind: str
    target_id: str


@dataclass(frozen=True)
class McpInvocationCorrelation:
    trace_id: str
    span_id: str | None = None
    request_id: str | None = None


@dataclass(frozen=True)
class McpToolInvocationStarted:
    interaction_type: McpInteractionType
    tool: McpToolIdentity
    actor: McpInvocationActor
    started_at_unix_nano: int
    correlation: McpInvocationCorrelation | None = None


class McpToolInvocationEvent(Protocol):
    started: McpToolInvocationStarted
    duration_ms: float

    @property
    def outcome(self) -> McpToolInvocationOutcome: ...


@dataclass(frozen=True)
class McpToolInvocationSucceeded:
    started: McpToolInvocationStarted
    duration_ms: float

    @property
    def outcome(self) -> Literal[McpToolInvocationOutcome.SUCCESS]:
        return McpToolInvocationOutcome.SUCCESS


@dataclass(frozen=True)
class McpToolInvocationFailed:
    started: McpToolInvocationStarted
    duration_ms: float
    failure_category: McpToolInvocationFailureCategory
    diagnostic: InvocationFailureDiagnostic | NoInvocationFailureDiagnostic = field(
        default_factory=NoInvocationFailureDiagnostic,
    )
    evidence: InvocationFailureEvidence | None = None

    @property
    def outcome(self) -> Literal[McpToolInvocationOutcome.FAILURE]:
        return McpToolInvocationOutcome.FAILURE


McpToolInvocationCompleted = McpToolInvocationSucceeded | McpToolInvocationFailed


@dataclass(frozen=True)
class ToolInventoryObserved:
    identities: tuple[McpToolIdentity, ...]
