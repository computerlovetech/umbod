from collections.abc import Iterator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from time import monotonic_ns
from typing import Literal

from umbod.core.invocation.failure_evidence import InvocationFailureOrigin, exception_evidence
from umbod.core.signals import SignalPublisher
from umbod.tracing import operation_span

Operation = Literal[
    "open_client", "close_client", "get_object", "head_object", "put_object",
    "read_body", "close_body", "presign_get", "presign_put", "create_multipart_upload",
    "upload_part", "complete_multipart_upload", "abort_multipart_upload",
]
Category = Literal[
    "credentials", "access_denied", "timeout", "connection", "throttled",
    "service", "not_found", "conflict", "request", "unknown",
]
_CODES: dict[str, Category] = {
    "AccessDenied": "access_denied", "Forbidden": "access_denied", "403": "access_denied",
    "InvalidAccessKeyId": "credentials", "SignatureDoesNotMatch": "credentials",
    "ExpiredToken": "credentials", "InvalidToken": "credentials",
    "SlowDown": "throttled", "Throttling": "throttled", "ThrottlingException": "throttled",
    "RequestTimeout": "timeout", "RequestTimeoutException": "timeout",
    "InternalError": "service", "ServiceUnavailable": "service",
    "NoSuchKey": "not_found", "NotFound": "not_found", "404": "not_found",
    "NoSuchBucket": "not_found", "NoSuchUpload": "not_found",
    "PreconditionFailed": "conflict", "ConditionalRequestConflict": "conflict",
    "InvalidRequest": "request", "AuthorizationHeaderMalformed": "request",
    "PermanentRedirect": "request", "InvalidPart": "request", "BadDigest": "request",
}
_STATUSES: dict[int, Category] = {
    301: "request", 307: "request", 400: "request", 401: "credentials", 403: "access_denied",
    404: "not_found", 408: "timeout", 409: "conflict", 412: "conflict", 413: "request",
    416: "request", 429: "throttled", 500: "service", 502: "service", 503: "service", 504: "timeout",
}


_verifying_upload = ContextVar("s3_verifying_upload", default=False)


@contextmanager
def verifying_upload() -> Iterator[None]:
    with _verifying_upload.set(True):
        yield


@dataclass(frozen=True, slots=True)
class S3Failure:
    operation: Operation
    category: Category
    aws_code: str
    status_code: int
    elapsed_ms: int
    exception_type: str
    stacktrace: str

    @property
    def retryable(self) -> bool:
        return self.category in {"throttled", "timeout", "connection", "service"}


def _classify(error: Exception) -> tuple[Category, str, int]:
    from aiohttp import ClientConnectionError, ClientPayloadError
    from botocore import exceptions as sdk

    if isinstance(error, sdk.ClientError):
        match error.response:
            case {"Error": {"Code": str(value)}} if type(value) is str and value in _CODES:
                code = value
            case _:
                code = "unknown"
        match error.response:
            case {"ResponseMetadata": {"HTTPStatusCode": int(number)}} if type(number) is int and number in _STATUSES:
                status = number
            case _:
                status = 0
        return _CODES.get(code, _STATUSES.get(status, "unknown")), code, status
    if isinstance(error, (sdk.NoCredentialsError, sdk.PartialCredentialsError, sdk.CredentialRetrievalError)):
        return "credentials", "unknown", 0
    if isinstance(error, (TimeoutError, sdk.ConnectTimeoutError, sdk.ReadTimeoutError)):
        return "timeout", "unknown", 0
    if isinstance(error, (sdk.ConnectionError, sdk.ConnectionClosedError, ClientConnectionError, ClientPayloadError)):
        return "connection", "unknown", 0
    return "unknown", "unknown", 0


def _publish(
    failures: SignalPublisher[S3Failure], operation: Operation, error: Exception, elapsed_ms: int,
) -> None:
    category, code, status = _classify(error)
    if operation == "head_object" and code in ("NoSuchKey", "404"):
        return
    if operation == "get_object" and _verifying_upload.get() and code in ("NoSuchKey", "NotFound", "404"):
        return
    evidence = exception_evidence(error, InvocationFailureOrigin.INTERNAL)
    failures.send(S3Failure(
        operation=operation, category=category, aws_code=code, status_code=status,
        elapsed_ms=elapsed_ms, exception_type=evidence.exception_type[:256],
        stacktrace=evidence.stacktrace[:4096],
    ))


@contextmanager
def observe(failures: SignalPublisher[S3Failure], operation: Operation) -> Iterator[None]:
    start = monotonic_ns()
    if operation == "read_body":
        try:
            yield
        except Exception as error:
            with suppress(Exception), operation_span("s3.read_body"):
                _publish(failures, operation, error, (monotonic_ns() - start) // 1_000_000)
            raise
        return
    with operation_span(f"s3.{operation}"):
        try:
            yield
        except Exception as error:
            with suppress(Exception):
                _publish(failures, operation, error, (monotonic_ns() - start) // 1_000_000)
            raise
