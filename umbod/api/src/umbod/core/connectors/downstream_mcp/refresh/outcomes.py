from dataclasses import dataclass, field
from enum import StrEnum

from umbod.core.connectors.downstream_mcp.discovery_evidence import (
    DiscoveryEvidenceUnavailable,
    DiscoveryFailureEvidence,
)


class RefreshSkipReason(StrEnum):
    MISSING_CONNECTOR = "missing_connector"
    PERSONAL_CONNECTOR = "personal_connector"
    NO_SHARED_CREDENTIALS = "no_shared_credentials"


@dataclass(frozen=True)
class RefreshSkipped:
    reason: RefreshSkipReason


@dataclass(frozen=True)
class RefreshObsolete:
    pass


@dataclass(frozen=True)
class RefreshFailureDiagnostic:
    reason: str
    evidence: DiscoveryFailureEvidence | DiscoveryEvidenceUnavailable = field(repr=False)


@dataclass(frozen=True)
class RefreshObsoleteFailure(RefreshObsolete):
    diagnostic: RefreshFailureDiagnostic


@dataclass(frozen=True)
class RefreshFailed:
    diagnostic: RefreshFailureDiagnostic


@dataclass(frozen=True)
class RefreshRejected:
    diagnostic: RefreshFailureDiagnostic


@dataclass(frozen=True)
class RefreshSucceeded:
    pass


type RefreshOutcome = RefreshSkipped | RefreshObsolete | RefreshFailed | RefreshRejected | RefreshSucceeded
