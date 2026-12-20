import base64
import socket
from urllib.parse import quote_plus

import anyio
import httpcore2

from ...personal.oauth.failures import OAuthFailureEvidence, OAuthFailureStage
from umbod.core.invocation.diagnostics import DownstreamHttpResponse, DownstreamResponseEvidence, NoDownstreamResponse
from .failure import OAuthOperationProgress, OAuthTransportFailure, adapter_failure_evidence, rejected_response
from .transport import BasicOAuthHttpAuthentication, OAuthDestination, OAuthHttpRequest, OAuthHttpResponse
from .validation import MAX_BODY_BYTES, validated_url
from umbod.core.network import McpAddressPolicy, resolve_checked_addresses


def request_cancellation(error: BaseException, cancelled_error: type[BaseException]) -> BaseException | None:
    pending: list[tuple[BaseException, BaseExceptionGroup[BaseException] | None]] = [(error, None)]
    visited: set[int] = set()
    while pending:
        current, group = pending.pop()
        if id(current) in visited:
            continue
        visited.add(id(current))
        if isinstance(current, cancelled_error):
            return group or current
        if isinstance(current, BaseExceptionGroup) and not isinstance(current, Exception):
            group = group or current
        if isinstance(current, (TimeoutError, httpcore2.TimeoutException)):
            continue
        for linked_error in (current.__context__, current.__cause__):
            if linked_error is not None:
                pending.append((linked_error, group))
        if isinstance(current, BaseExceptionGroup):
            pending.extend((child, group) for child in reversed(current.exceptions))
    return None


def response_failure_evidence(
    error: Exception, stage: OAuthFailureStage, response: DownstreamResponseEvidence,
) -> OAuthFailureEvidence:
    evidence = adapter_failure_evidence(error, stage)
    return evidence.model_copy(update={
        "downstream_response": response,
        "reason": "invalid_response" if isinstance(error, (ValueError, httpcore2.ProtocolError)) else evidence.reason,
    })


def _prepare_request(command: OAuthHttpRequest) -> tuple[bytes, list[tuple[bytes, bytes]]]:
    validated_url(command.url)
    body = command.body.get_secret_value().encode("utf-8")
    if len(body) > MAX_BODY_BYTES:
        raise ValueError("Request too large")
    headers = [(b"accept", b"application/json")]
    if command.content_type:
        headers.append((b"content-type", command.content_type.encode("ascii")))
    if isinstance(command.authentication, BasicOAuthHttpAuthentication):
        client_id = quote_plus(command.authentication.client_id.get_secret_value(), encoding="utf-8")
        client_secret = quote_plus(command.authentication.client_secret.get_secret_value(), encoding="utf-8")
        credentials = base64.b64encode(f"{client_id}:{client_secret}".encode("ascii"))
        headers.append((b"authorization", b"Basic " + credentials))
    return body, headers


def _record_response_evidence(
    response: httpcore2.Response, downstream_response: DownstreamHttpResponse, progress: OAuthOperationProgress,
) -> OAuthFailureEvidence | None:
    progress.evidence = progress.evidence.model_copy(update={"downstream_response": downstream_response})
    if not 200 <= response.status < 300:
        evidence = rejected_response(progress.stage, response.status).evidence
        progress.evidence = evidence
        return evidence
    return None


async def _read_bounded_response(response: httpcore2.Response) -> OAuthHttpResponse:
    if 300 <= response.status < 400:
        raise ValueError("Redirect is unsupported")
    for key, value in response.headers:
        if key.lower() == b"content-encoding" and value.lower() != b"identity":
            raise ValueError("Encoded responses are unsupported")
        if key.lower() == b"content-length" and int(value) > MAX_BODY_BYTES:
            raise ValueError("Response too large")
    content = bytearray()
    async for chunk in response.aiter_stream():
        if len(content) + len(chunk) > MAX_BODY_BYTES:
            raise ValueError("Response too large")
        content.extend(chunk)
    return OAuthHttpResponse(status=response.status, body=bytes(content))


class OAuthRequestNotSent(OAuthTransportFailure):
    pass


def _check_submission(error: Exception, progress: OAuthOperationProgress, response: DownstreamResponseEvidence) -> None:
    if isinstance(response, NoDownstreamResponse) and isinstance(error, (httpcore2.ConnectError, httpcore2.ConnectTimeout, httpcore2.PoolTimeout, socket.gaierror)):
        raise OAuthRequestNotSent(response_failure_evidence(error, progress.stage, response)) from None


class SafeOAuthHttpTransport:
    def __init__(self, pool: httpcore2.AsyncConnectionPool, address_policy: McpAddressPolicy) -> None:
        self._pool = pool
        self._address_policy = address_policy

    async def validate_destination(self, command: OAuthDestination) -> None:
        try:
            parts = validated_url(command.url)
            with anyio.fail_after(10):
                await resolve_checked_addresses(parts.hostname, parts.port or 443, self._address_policy.validate)
        except (OSError, ValueError) as error:
            raise OAuthTransportFailure(adapter_failure_evidence(error, "discovery")) from None

    async def request(self, command: OAuthHttpRequest) -> OAuthHttpResponse:
        return await self.request_with_progress(command, OAuthOperationProgress("discovery"))

    async def request_with_progress(self, command: OAuthHttpRequest, progress: OAuthOperationProgress) -> OAuthHttpResponse:
        cancelled_error = anyio.get_cancelled_exc_class()
        evidence: OAuthFailureEvidence | None = None
        cancellation: BaseException | None = None
        deadline: anyio.CancelScope | None = None
        downstream_response: DownstreamResponseEvidence = NoDownstreamResponse()
        try:
            body, headers = _prepare_request(command)
            with anyio.fail_after(20) as deadline:
                async with self._pool.stream(
                    method=command.method, url=command.url, content=body, headers=headers,
                    extensions={"timeout": {"connect": 10.0, "read": 10.0, "write": 10.0, "pool": 10.0}},
                ) as response:
                    downstream_response = DownstreamHttpResponse(status_code=response.status)
                    evidence = _record_response_evidence(response, downstream_response, progress)
                    try:
                        return await _read_bounded_response(response)
                    except cancelled_error as error:
                        cancellation = error
                        raise
                    except Exception as error:
                        cancellation = request_cancellation(error, cancelled_error)
                        if cancellation is None and evidence is None:
                            evidence = response_failure_evidence(error, progress.stage, downstream_response)
                            progress.evidence = evidence
                        raise
                    except BaseExceptionGroup as error:
                        cancellation = request_cancellation(error, cancelled_error)
                        raise
        except (TimeoutError, httpcore2.TimeoutException) as error:
            if deadline is not None and deadline.cancel_called:
                evidence = evidence or progress.evidence
            elif cancellation is not None:
                raise cancellation from None
            else:
                _check_submission(error, progress, downstream_response)
                evidence = evidence or response_failure_evidence(error, progress.stage, downstream_response)
        except Exception as error:
            cancellation = cancellation or request_cancellation(error, cancelled_error)
            if cancellation is not None:
                if deadline is None or not deadline.cancel_called:
                    raise cancellation from None
                evidence = evidence or progress.evidence
            else:
                _check_submission(error, progress, downstream_response)
                evidence = evidence or response_failure_evidence(error, progress.stage, downstream_response)
        progress.evidence = evidence
        raise OAuthTransportFailure(evidence) from None
