import asyncio
from dataclasses import FrozenInstanceError

import pytest
from botocore.exceptions import ClientError, NoCredentialsError, ReadTimeoutError

from tests.umbod.infrastructure.filesystem.test_s3_content import FakeBackend, chunks, collect, configuration
from tests.umbod.infrastructure.filesystem.test_s3_downloads import DownloadBackend, download_request
from tests.umbod.infrastructure.filesystem.test_s3_uploads import TransferBackend, transfer_request
from umbod.core.diagnostics import PublishingSignalFailureHandler
from umbod.core.filesystem import StorageFailure
from umbod.core.filesystem.uploads.errors import UploadConflict
from umbod.core.signals import Signal
from umbod.infrastructure.filesystem import create_content_driver
from umbod.infrastructure.filesystem.s3 import composition
from umbod.infrastructure.filesystem.s3.diagnostics import S3Failure
from umbod.infrastructure.filesystem.s3.observed import ObservedClientProvider
from umbod.infrastructure.filesystem.s3_content import S3Content
from umbod.logging import create_application_failure_signal
from umbod.tracing import current_trace, operation_span


@pytest.fixture
def events() -> list[S3Failure]:
    return []


@pytest.fixture
def failures(events: list[S3Failure]) -> Signal[S3Failure]:
    signal = Signal[S3Failure](PublishingSignalFailureHandler(create_application_failure_signal()))
    signal.connect("capture", events.append)
    return signal


@pytest.mark.asyncio
@pytest.mark.parametrize(("code", "status", "safe_code", "safe_status", "category", "retryable"), [
    ("AccessDenied", 403, "AccessDenied", 403, "access_denied", False),
    ("SlowDown", 503, "SlowDown", 503, "throttled", True),
    ("NoSuchBucket", 404, "NoSuchBucket", 404, "not_found", False),
    ("NoSuchKey", 404, "NoSuchKey", 404, "not_found", False),
    ("private-value", 999, "unknown", 0, "unknown", False),
    ("private-value", 500, "unknown", 500, "service", True),
])
async def test_failure_is_sanitized_before_publication(
    failures: Signal[S3Failure], events: list[S3Failure], code: str, status: int, safe_code: str,
    safe_status: int, category: str, retryable: bool,
) -> None:
    backend = FakeBackend()
    backend.failure = "get"
    backend.failure_error = ClientError({
        "Error": {"Code": code, "Message": "private-value"},
        "ResponseMetadata": {"HTTPStatusCode": status, "RequestId": "private-value"},
    }, "private-value")
    content = S3Content(configuration(), ObservedClientProvider(backend.provider, failures))
    with pytest.raises(StorageFailure, match="Cannot read content object"):
        await collect(content.get("a" * 32))

    event, = events
    assert (event.operation, event.category, event.retryable) == ("get_object", category, retryable)
    assert (event.aws_code, event.status_code) == (safe_code, safe_status)
    assert event.elapsed_ms >= 0
    assert event.exception_type == "ClientError"
    assert "ClientError: [message omitted]" in event.stacktrace
    assert "private-value" not in repr(event)
    with pytest.raises(FrozenInstanceError):
        setattr(event, "category", "changed")


@pytest.mark.asyncio
@pytest.mark.parametrize(("step", "operation"), [
    ("enter", "open_client"), ("put", "put_object"), ("create", "create_multipart_upload"),
    ("upload", "upload_part"), ("complete", "complete_multipart_upload"),
    ("abort", "abort_multipart_upload"), ("exit", "close_client"),
])
async def test_write_failure_reported_once_at_sdk_boundary(
    monkeypatch: pytest.MonkeyPatch, failures: Signal[S3Failure], events: list[S3Failure],
    step: str, operation: str,
) -> None:
    monkeypatch.setattr("umbod.infrastructure.filesystem.s3_content.PART_SIZE", 8)
    backend = DownloadBackend()
    backend.failure = step
    if step == "abort":
        backend.malformed = "upload"
    content = S3Content(configuration(), ObservedClientProvider(backend.provider, failures))
    with pytest.raises(StorageFailure, match="Cannot store content object"):
        await content.put(chunks(b"x" if step == "put" else b"x" * 17))

    event, = events
    assert (event.operation, event.category, event.retryable) == (operation, "connection", True)
    assert "secret.storage" not in repr(event)
    assert backend.active == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("upload", [True, False])
async def test_presign_failure_does_not_publish_parameters(
    failures: Signal[S3Failure], events: list[S3Failure], upload: bool,
) -> None:
    backend = DownloadBackend()
    backend.failure = "put_object" if upload else "get_object"
    backend.failure_error = NoCredentialsError()
    content = S3Content(configuration(), ObservedClientProvider(backend.provider, failures))
    operation = (
        content.prepare_transfer(transfer_request()) if upload
        else content.prepare_download(download_request("private-value"))
    )
    with pytest.raises(StorageFailure):
        await operation

    event, = events
    assert event.operation == ("presign_put" if upload else "presign_get")
    assert event.category == "credentials"
    assert "private-value" not in repr(event)
    assert "test-bucket" not in repr(event)


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["404", "NotFound", "NoSuchKey"])
async def test_expected_upload_miss_is_quiet(
    failures: Signal[S3Failure], events: list[S3Failure], code: str,
) -> None:
    backend = TransferBackend()
    backend.failure = "sdk:" + code
    content = S3Content(configuration(), ObservedClientProvider(backend.provider, failures))
    with pytest.raises(UploadConflict):
        await content.verify_transfer(transfer_request())
    assert events == []


@pytest.mark.asyncio
async def test_body_failure_precedes_cleanup_and_survives_receiver_failure(events: list[S3Failure]) -> None:
    backend = FakeBackend()
    backend.failure = "read"
    backend.failure_error = ReadTimeoutError(endpoint_url="https://private-value")
    signal = Signal[S3Failure](PublishingSignalFailureHandler(create_application_failure_signal()))
    closed: list[bool] = []

    def broken(event: S3Failure) -> None:
        closed.append(backend.bodies[0].closed)
        raise ValueError("observer failed")

    signal.connect("broken", broken)
    signal.connect("capture", events.append)
    content = S3Content(configuration(), ObservedClientProvider(backend.provider, signal))
    reference = await content.put(chunks(b"data"))
    with pytest.raises(StorageFailure, match="Cannot read content object"):
        await collect(content.get(reference.key))

    event, = events
    assert (event.operation, event.category, event.retryable) == ("read_body", "timeout", True)
    assert closed == [False]
    assert backend.bodies[0].closed
    assert backend.active == 0


@pytest.mark.asyncio
async def test_cancelled_operation_settles_without_failure_event(
    failures: Signal[S3Failure], events: list[S3Failure],
) -> None:
    backend = FakeBackend()
    backend.block = "put"
    content = S3Content(configuration(), ObservedClientProvider(backend.provider, failures))
    task = asyncio.create_task(content.put(chunks(b"data")))
    await asyncio.wait_for(backend.entered.wait(), 2)
    task.cancel("original")
    backend.release.set()
    with pytest.raises(asyncio.CancelledError, match="original"):
        await asyncio.wait_for(task, 2)
    assert backend.active == 0
    assert events == []


@pytest.mark.asyncio
async def test_factory_logs_once_inside_operation_span(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    backend = FakeBackend()
    backend.failure = "enter"
    monkeypatch.setattr(composition, "SDKClientProvider", lambda config: backend.provider)
    content = create_content_driver(configuration())
    with operation_span("test.parent"):
        parent = current_trace()
        with pytest.raises(StorageFailure):
            await content.put(chunks(b"private-value"))
        assert current_trace() == parent

    record, = [entry for entry in caplog.records if entry.name == "umbod.structured"]
    attributes = vars(record)["structured_attributes"]
    assert attributes["event.name"] == "s3.operation.failed"
    assert attributes["operation"] == "open_client"
    assert attributes["category"] == "connection"
    assert "secret.storage" not in repr(vars(record))
    assert parent is not None
    assert vars(record)["trace_id"] == parent.trace_id
    assert vars(record)["span_id"] and vars(record)["span_id"] != parent.span_id
