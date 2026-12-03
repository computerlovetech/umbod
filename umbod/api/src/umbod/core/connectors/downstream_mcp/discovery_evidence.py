from time import monotonic
from typing import Annotated, Literal

from pydantic import ConfigDict, Field

from umbod.core.invocation.failure_evidence import InvocationFailureOrigin, exception_evidence
from umbod.proxies import Model

ProbeFailureCode = Literal[
    "oauth_disabled",
    "endpoint_not_found",
    "auth_rejected",
    "unreachable",
    "timeout",
    "invalid_mcp_protocol",
    "unsafe_redirect",
    "redirect_limit_exceeded",
]
DiscoveryFailureReason = ProbeFailureCode | Literal["downstream_http_error", "unexpected_failure"]
DiscoveryStage = Literal[
    "connection_setup", "initialize", "list_capabilities", "close_session", "map_capabilities", "validate_catalog", "redirect",
]


class DiscoveryDiagnosticModel(Model):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


class DiscoveryExceptionEvidence(DiscoveryDiagnosticModel):
    exception_type: Annotated[str, Field(min_length=1, max_length=4096)]
    stacktrace: Annotated[str, Field(min_length=1, max_length=4096)]


class DiscoveryHttpResponseEvidence(DiscoveryDiagnosticModel):
    status_code: Annotated[int, Field(ge=100, le=599)]


class DiscoveryDeadlineEvidence(DiscoveryDiagnosticModel):
    timeout_ms: Annotated[int, Field(ge=1)]


DiscoveryFailureDetail = DiscoveryExceptionEvidence | DiscoveryHttpResponseEvidence | DiscoveryDeadlineEvidence


class DiscoveryFailureEvidence(DiscoveryDiagnosticModel):
    reason: DiscoveryFailureReason
    stage: DiscoveryStage
    elapsed_ms: Annotated[int, Field(ge=0)]
    details: Annotated[tuple[DiscoveryFailureDetail, ...], Field(max_length=3)]


class DiscoveryEvidenceUnavailable(DiscoveryDiagnosticModel):
    pass


def discovery_failure_evidence(
    reason: DiscoveryFailureReason,
    stage: DiscoveryStage,
    started_at: float,
    details: tuple[DiscoveryFailureDetail, ...],
) -> DiscoveryFailureEvidence:
    return DiscoveryFailureEvidence(
        reason=reason,
        stage=stage,
        elapsed_ms=int((monotonic() - started_at) * 1000),
        details=details,
    )


def discovery_exception_evidence(error: Exception) -> DiscoveryExceptionEvidence:
    evidence = exception_evidence(error, InvocationFailureOrigin.MCP)
    stacktrace = evidence.stacktrace
    if len(stacktrace) > 4096:
        stacktrace = stacktrace[:4064] + "\n[stacktrace truncated]"
    return DiscoveryExceptionEvidence(
        exception_type=evidence.exception_type[:4096],
        stacktrace=stacktrace,
    )
