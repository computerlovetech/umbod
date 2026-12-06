from enum import StrEnum
from typing import Protocol

from .failures import OAuthFailureEvidence


class OAuthCleanupOperation(StrEnum):
    ABORT_PREPARATION = "abort_preparation"
    FAIL_ATTEMPT = "fail_attempt"


class PersonalOAuthFailureObserver(Protocol):
    def report(self, connector_id: str, evidence: OAuthFailureEvidence) -> None: ...

    def report_cleanup(self, connector_id: str, operation: OAuthCleanupOperation) -> None: ...
