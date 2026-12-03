from typing import get_args

from umbod.core.connectors.downstream_mcp.discovery_evidence import (
    DiscoveryDeadlineEvidence,
    DiscoveryEvidenceUnavailable,
    DiscoveryExceptionEvidence,
    DiscoveryFailureEvidence,
    DiscoveryHttpResponseEvidence,
    ProbeFailureCode,
)

from .capture import _identifier_fingerprint
from .models import ApplicationFailure, ApplicationFailureKind, FailureAttribute, NoFailureContext

_SAFE_PROBE_REASONS = frozenset(get_args(ProbeFailureCode))


def downstream_discovery_failure(
    connector_id: str,
    classified_reason: str,
    evidence: DiscoveryFailureEvidence | DiscoveryEvidenceUnavailable,
    failure_count: int,
    elapsed_ms: int,
) -> ApplicationFailure:
    kind = ApplicationFailureKind.DOWNSTREAM_DISCOVERY
    _, component, operation, default_reason = kind.value
    reason = classified_reason if classified_reason in _SAFE_PROBE_REASONS else default_reason
    attributes: dict[FailureAttribute, str | int] = {
        "event.name": "application.failure",
        "component": component,
        "operation": operation,
        "reason": reason,
        "discovery.reason": reason,
        "discovery.stage": "unknown",
        "discovery.elapsed_ms": elapsed_ms,
        "outcome": "failure",
        "connector.id_hash": _identifier_fingerprint(connector_id),
        "failure_count": failure_count,
    }
    if isinstance(evidence, DiscoveryFailureEvidence):
        attributes.update(_discovery_evidence_attributes(evidence))
    return ApplicationFailure(
        kind=kind, attributes=tuple(attributes.items()), correlation=NoFailureContext(),
    )


def _discovery_evidence_attributes(evidence: DiscoveryFailureEvidence) -> dict[FailureAttribute, str | int]:
    attributes: dict[FailureAttribute, str | int] = {
        "reason": evidence.reason,
        "failure.origin": "internal" if evidence.reason == "unexpected_failure" else "downstream_mcp",
        "discovery.reason": evidence.reason,
        "discovery.stage": evidence.stage,
        "discovery.elapsed_ms": evidence.elapsed_ms,
    }
    for detail in evidence.details:
        match detail:
            case DiscoveryDeadlineEvidence(timeout_ms=timeout_ms):
                attributes["discovery.timeout_ms"] = timeout_ms
            case DiscoveryHttpResponseEvidence(status_code=status_code):
                attributes["discovery.downstream.http.status_code"] = status_code
            case DiscoveryExceptionEvidence(exception_type=exception_type, stacktrace=stacktrace):
                attributes["exception.type"] = exception_type
                attributes["exception.stacktrace"] = stacktrace
    return attributes
