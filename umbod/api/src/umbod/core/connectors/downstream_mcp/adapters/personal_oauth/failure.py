from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Protocol, runtime_checkable

import anyio
import httpcore2

from .transport import OAuthHttpRequest, OAuthHttpResponse, OAuthHttpTransport

from ...personal.oauth.failures import OAuthEvidenceError, OAuthFailureEvidence, OAuthFailureStage, oauth_failure_evidence
from ...personal.oauth.authorization import PersonalOAuthProviderFailure, PersonalOAuthProviderUnsupported
from umbod.core.invocation.diagnostics import DownstreamHttpResponse, DownstreamResponseEvidence, NoDownstreamResponse


class OAuthOperationProgress:
    def __init__(self, stage: OAuthFailureStage) -> None:
        self.begin(stage)

    def begin(self, stage: OAuthFailureStage) -> None:
        self.stage = stage
        self.evidence = OAuthFailureEvidence(
            stage=stage, reason="timeout", downstream_response=NoDownstreamResponse(),
        )

    def failure_evidence(self, error: Exception) -> OAuthFailureEvidence:
        return self.evidence if isinstance(error, TimeoutError) else oauth_failure_evidence(error, self.stage)


async def bounded_oauth_operation[Result](
    operation: Callable[[OAuthOperationProgress], Awaitable[Result]],
) -> Result:
    progress = OAuthOperationProgress(stage="discovery")
    try:
        with anyio.fail_after(60):
            return await operation(progress)
    except (PersonalOAuthProviderFailure, PersonalOAuthProviderUnsupported):
        raise
    except ValueError:
        raise PersonalOAuthProviderUnsupported(OAuthFailureEvidence(
            stage=progress.stage, reason="invalid_response", downstream_response=NoDownstreamResponse(),
        )) from None
    except Exception as error:
        raise PersonalOAuthProviderFailure(progress.failure_evidence(error)) from None


@runtime_checkable
class ProgressOAuthHttpTransport(Protocol):
    async def request_with_progress(self, command: OAuthHttpRequest, progress: OAuthOperationProgress) -> OAuthHttpResponse: ...


async def request_with_progress(
    transport: OAuthHttpTransport, command: OAuthHttpRequest, progress: OAuthOperationProgress, stage: OAuthFailureStage,
) -> OAuthHttpResponse:
    progress.begin(stage)
    if isinstance(transport, ProgressOAuthHttpTransport):
        return await transport.request_with_progress(command, progress)
    return await transport.request(command)


def adapter_failure_evidence(error: Exception, stage: OAuthFailureStage) -> OAuthFailureEvidence:
    evidence = oauth_failure_evidence(error, stage)
    if isinstance(error, OAuthEvidenceError):
        return evidence
    current: BaseException | None = error
    primary: BaseException = error
    visited: set[int] = set()
    for _ in range(8):
        if not isinstance(current, Exception) or id(current) in visited:
            break
        visited.add(id(current))
        if isinstance(current, OAuthEvidenceError):
            return current.evidence
        primary = current
        current = current.__cause__ or current.__context__
    evidence = oauth_failure_evidence(primary, stage)
    if isinstance(primary, httpcore2.TimeoutException):
        return evidence.model_copy(update={"reason": "timeout"})
    if isinstance(primary, httpcore2.NetworkError):
        return evidence.model_copy(update={"reason": "network_failure"})
    return evidence


class OAuthTransportFailure(PersonalOAuthProviderFailure):
    def __init__(self, evidence: OAuthFailureEvidence) -> None:
        super().__init__(evidence)


def _sanitized_boundary_failure(
    error: Exception, stage: OAuthFailureStage, response: DownstreamResponseEvidence,
) -> OAuthEvidenceError:
    evidence = adapter_failure_evidence(error, stage)
    if isinstance(error, OAuthTransportFailure):
        evidence = evidence.model_copy(update={"stage": stage})
    elif isinstance(error, OAuthEvidenceError):
        if isinstance(error, PersonalOAuthProviderUnsupported) and isinstance(evidence.downstream_response, NoDownstreamResponse):
            evidence = evidence.model_copy(update={"downstream_response": response})
        return type(error)(evidence)
    else:
        evidence = evidence.model_copy(update={
            "downstream_response": response,
            "reason": "invalid_response" if isinstance(error, (ValueError, OverflowError)) else evidence.reason,
        })
    if stage in ("discovery", "registration") and evidence.reason == "invalid_response":
        return PersonalOAuthProviderUnsupported(evidence)
    return PersonalOAuthProviderFailure(evidence)


@contextmanager
def oauth_failure_boundary(stage: OAuthFailureStage, response: DownstreamResponseEvidence) -> Iterator[None]:
    try:
        yield
    except Exception as error:  # nosemgrep: python.no-catch-all
        failure = _sanitized_boundary_failure(error, stage, response)
    else:
        return
    try:
        raise failure from None
    finally:
        failure.__context__ = None


def rejected_response(stage: OAuthFailureStage, status: int) -> PersonalOAuthProviderFailure:
    return PersonalOAuthProviderFailure(OAuthFailureEvidence(
        stage=stage, reason="provider_rejected", downstream_response=DownstreamHttpResponse(status_code=status),
    ))
