import gzip
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timezone
from typing import Literal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.protobuf.message import Message
from google.rpc.status_pb2 import Status
from httpx2 import Response
from pydantic import SecretStr
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)

from tests.support.telemetry_authentication import TELEMETRY_OWNER, authorize_telemetry_token
from umbod.config import AppConfig, OtlpReceiverConfig
from umbod.core.personal_access_tokens import TokenOwner
from umbod.rest.authentication.access_tokens import AccessTokenUnavailable, get_access_token_verifier
from umbod.core.telemetry import TelemetryExport, TelemetrySignal, TelemetryUnavailable
from umbod.core.telemetry.analytics import (
    ArchivedLogWriteBatch,
    ArchivedSignalBatch,
    LogAppendBatch,
    LogDimension,
    LogWriteBatch,
    OwnedLog,
    analytics_owner_id,
    TelemetryAnalyticsUnavailable,
    TelemetryAnalyticsWriter,
)
from umbod.infrastructure import install_telemetry_receiver
from umbod.rest.telemetry.dependencies import get_analytics_writer, get_raw_archive_all_signals, get_raw_archive_enabled, get_telemetry_sink


class RecordingSink:
    def __init__(self, unavailable: bool = False) -> None:
        self.batches: list[TelemetryExport] = []
        self.unavailable = unavailable

    def export(self, batch: TelemetryExport) -> None:
        if self.unavailable:
            raise TelemetryUnavailable("private sink failure ingestion-secret")
        self.batches.append(batch)


class RecordingAnalyticsWriter:
    def __init__(self, unavailable: bool = False) -> None:
        self.batches: list[LogAppendBatch] = []
        self.signals: list[ArchivedSignalBatch] = []
        self.unavailable = unavailable

    async def append_signal(self, batch: ArchivedSignalBatch) -> None:
        if self.unavailable:
            raise TelemetryAnalyticsUnavailable("private analytics failure ingestion-secret")
        self.signals.append(batch)

    async def append_logs(self, batch: LogAppendBatch) -> None:
        if self.unavailable:
            raise TelemetryAnalyticsUnavailable(
                "private analytics failure ingestion-secret"
            )
        self.batches.append(batch)


@pytest.fixture
def config() -> AppConfig:
    return AppConfig(
        otlp_receiver=OtlpReceiverConfig(enabled=True)
    )


@pytest.fixture
def sink() -> RecordingSink:
    return RecordingSink()


@pytest.fixture
def writer() -> RecordingAnalyticsWriter:
    return RecordingAnalyticsWriter()


@contextmanager
def receiver_client(
    config: AppConfig, sink: RecordingSink, writer: RecordingAnalyticsWriter, *, archive_enabled: bool = False, all_signals: bool = False,
) -> Iterator[TestClient]:
    app = FastAPI()
    install_telemetry_receiver(app, config)
    authorize_telemetry_token(app, "ingestion-secret")

    def provide_sink() -> RecordingSink:
        return sink

    def provide_writer() -> TelemetryAnalyticsWriter:
        return writer

    def capture_archive() -> bool:
        return True

    app.dependency_overrides[get_telemetry_sink] = provide_sink
    app.dependency_overrides[get_analytics_writer] = provide_writer
    if archive_enabled or all_signals:
        app.dependency_overrides[get_raw_archive_enabled] = capture_archive
    if all_signals:
        app.dependency_overrides[get_raw_archive_all_signals] = capture_archive
    with TestClient(app) as client:
        yield client


@pytest.fixture
def client(
    config: AppConfig, sink: RecordingSink, writer: RecordingAnalyticsWriter
) -> Iterator[TestClient]:
    with receiver_client(config, sink, writer) as receiver:
        yield receiver


def export_request(signal: TelemetrySignal) -> Message:
    if signal == TelemetrySignal.LOGS:
        request = ExportLogsServiceRequest()
        resource = request.resource_logs.add()
        resource.resource.attributes.add(
            key="service.name"
        ).value.string_value = "coding-agent"
        record = resource.scope_logs.add().log_records.add(
            severity_text="INFO", event_name="tool.called"
        )
        record.body.string_value = "private telemetry payload"
        record.attributes.add(key="session.id").value.string_value = "session-1"
        record.attributes.add(key="tool.name").value.string_value = "read-file"
        return request
    if signal == TelemetrySignal.METRICS:
        request = ExportMetricsServiceRequest()
        request.resource_metrics.add().scope_metrics.add().metrics.add(
            name="tokens"
        ).sum.data_points.add(as_int=2**63 - 1)
        return request
    request = ExportTraceServiceRequest()
    request.resource_spans.add().scope_spans.add().spans.add(
        name="operation", trace_id=b"\xab" * 16, span_id=b"\xcd" * 8
    )
    return request


def headers(encoding: str = "identity") -> dict[str, str]:
    return {
        "Content-Type": "application/x-protobuf",
        "Authorization": "Bearer ingestion-secret",
        "Content-Encoding": encoding,
    }


def assert_binary_error(
    response: Response, status_code: int, code: int, message: str
) -> None:
    assert response.status_code == status_code
    assert response.headers["content-type"] == "application/x-protobuf"
    status = Status.FromString(response.content)
    assert status.code == code
    assert status.message == message
    assert not status.details
    assert b"ingestion-secret" not in response.content
    assert b"private" not in response.content


@pytest.mark.parametrize(
    "signal,response_type,encoding",
    [
        (TelemetrySignal.LOGS, ExportLogsServiceResponse, "identity"),
        (TelemetrySignal.METRICS, ExportMetricsServiceResponse, "identity"),
        (TelemetrySignal.TRACES, ExportTraceServiceResponse, "identity"),
        (TelemetrySignal.LOGS, ExportLogsServiceResponse, "gzip"),
    ],
)
def test_all_signals_accept_binary_exports_and_return_decodable_empty_success(
    client: TestClient,
    sink: RecordingSink,
    writer: RecordingAnalyticsWriter,
    signal: TelemetrySignal,
    response_type: type[Message],
    encoding: str,
) -> None:
    body = export_request(signal).SerializeToString()
    response = client.post(
        f"/v1/{signal.value}",
        content=gzip.compress(body) if encoding == "gzip" else body,
        headers=headers(encoding),
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-protobuf"
    assert response.content == b""
    assert response_type.FromString(response.content) == response_type()
    assert len(sink.batches) == 1
    assert sink.batches[0].signal == signal
    assert sink.batches[0].item_count == 1
    assert len(writer.batches) == (1 if signal == TelemetrySignal.LOGS else 0)
    assert not writer.signals


@pytest.mark.parametrize("signal,encoding", [
    *[(signal, "identity") for signal in TelemetrySignal],
    (TelemetrySignal.LOGS, "gzip"),
])
def test_zero_byte_exports_are_successful_without_analytics_writes(
    client: TestClient,
    sink: RecordingSink,
    writer: RecordingAnalyticsWriter,
    signal: TelemetrySignal,
    encoding: str,
) -> None:
    response = client.post(
        f"/v1/{signal.value}",
        content=gzip.compress(b"") if encoding == "gzip" else b"",
        headers=headers(encoding),
    )
    assert response.status_code == 200
    assert response.content == b""
    assert response.headers["content-type"] == "application/x-protobuf"
    assert all(batch.item_count == 0 and batch.payload == {} for batch in sink.batches)
    assert not writer.batches


def test_malformed_protobuf_never_reaches_writers(
    client: TestClient,
    sink: RecordingSink,
    writer: RecordingAnalyticsWriter,
) -> None:
    response = client.post("/v1/logs", content=b"\xff", headers=headers())
    assert_binary_error(response, 400, 3, "Invalid OTLP protobuf request")
    assert not sink.batches
    assert not writer.batches


@pytest.mark.parametrize(
    "authorization_headers",
    [
        [],
        [("Authorization", "")],
        [("Authorization", "Basic ingestion-secret")],
        [("Authorization", "Bearer incorrect")],
        [("Authorization", "Bearer")],
    ],
)
def test_authentication_errors_are_binary_before_parsing(
    client: TestClient,
    sink: RecordingSink,
    writer: RecordingAnalyticsWriter,
    authorization_headers: list[tuple[str, str]],
) -> None:
    request_headers = headers("unsupported")
    request_headers.pop("Authorization")
    request_headers.update(authorization_headers)
    response = client.post("/v1/logs", content=b"\xffprivate", headers=request_headers)
    assert_binary_error(
        response,
        401,
        16,
        "Invalid bearer credentials"
        if authorization_headers == [("Authorization", "Bearer incorrect")]
        else "Bearer authentication is required",
    )
    assert response.headers["www-authenticate"] == "Bearer"
    assert not sink.batches
    assert not writer.batches


def test_duplicate_tokens_return_safe_binary_authentication_error(
    client: TestClient, sink: RecordingSink, writer: RecordingAnalyticsWriter
) -> None:
    response = client.post(
        "/v1/logs",
        content=b"\xff",
        headers=[
            ("Content-Type", "application/x-protobuf"),
            ("Authorization", "Bearer ingestion-secret"),
            ("Authorization", "Bearer ingestion-secret"),
        ],
    )
    assert_binary_error(response, 401, 16, "Bearer authentication is required")
    assert not sink.batches
    assert not writer.batches


def test_disabled_receiver_returns_safe_binary_unavailable(
    config: AppConfig, sink: RecordingSink, writer: RecordingAnalyticsWriter
) -> None:
    config.otlp_receiver.enabled = False
    with receiver_client(config, sink, writer) as client:
        response = client.post("/v1/logs", content=b"\xffprivate", headers=headers())
    assert_binary_error(response, 503, 14, "Telemetry ingestion is disabled")
    assert not sink.batches
    assert not writer.batches


def test_unsupported_encoding_returns_binary_error_without_writes(
    client: TestClient,
    sink: RecordingSink,
    writer: RecordingAnalyticsWriter,
) -> None:
    response = client.post("/v1/logs", content=b"private", headers=headers("br"))
    assert_binary_error(response, 415, 3, "Unsupported content encoding")
    assert not sink.batches
    assert not writer.batches


def test_invalid_gzip_returns_safe_binary_error_without_writes(
    client: TestClient,
    sink: RecordingSink,
    writer: RecordingAnalyticsWriter,
) -> None:
    response = client.post(
        "/v1/logs", content=b"not gzip private", headers=headers("gzip")
    )
    assert_binary_error(response, 400, 3, "Invalid gzip body")
    assert not sink.batches
    assert not writer.batches


@pytest.mark.parametrize(
    "encoding,declared_length", [("identity", True), ("gzip", False)]
)
def test_wire_size_limit_applies_with_and_without_content_length(
    config: AppConfig,
    sink: RecordingSink,
    writer: RecordingAnalyticsWriter,
    encoding: str,
    declared_length: bool,
) -> None:
    body = export_request(TelemetrySignal.LOGS).SerializeToString()
    wire = gzip.compress(body) if encoding == "gzip" else body
    config.otlp_receiver.max_request_bytes = len(wire) - 1
    with receiver_client(config, sink, writer) as client:
        request = client.build_request(
            "POST", "/v1/logs", content=wire, headers=headers(encoding)
        )
        if not declared_length:
            del request.headers["content-length"]
        response = client.send(request)
    assert_binary_error(response, 413, 8, "Telemetry request too large")
    assert not sink.batches
    assert not writer.batches


def test_decompressed_size_limit_applies_to_small_compressed_export(
    config: AppConfig, sink: RecordingSink, writer: RecordingAnalyticsWriter
) -> None:
    request = ExportLogsServiceRequest()
    request.resource_logs.add().scope_logs.add().log_records.add().body.string_value = (
        "x" * 4096
    )
    body = request.SerializeToString()
    wire = gzip.compress(body)
    config.otlp_receiver.max_request_bytes = 256
    assert len(wire) < config.otlp_receiver.max_request_bytes < len(body)
    with receiver_client(config, sink, writer) as client:
        response = client.post("/v1/logs", content=wire, headers=headers("gzip"))
    assert_binary_error(response, 413, 8, "Telemetry request too large")
    assert not sink.batches
    assert not writer.batches


@pytest.mark.parametrize("encoding", ["identity", "gzip"])
def test_export_at_request_size_limit_is_accepted(
    config: AppConfig,
    sink: RecordingSink,
    writer: RecordingAnalyticsWriter,
    encoding: str,
) -> None:
    body = export_request(TelemetrySignal.LOGS).SerializeToString()
    wire = gzip.compress(body) if encoding == "gzip" else body
    config.otlp_receiver.max_request_bytes = max(len(wire), len(body))
    with receiver_client(config, sink, writer) as client:
        response = client.post("/v1/logs", content=wire, headers=headers(encoding))
    assert response.status_code == 200
    assert len(sink.batches) == 1
    assert len(writer.batches) == 1


def test_verifier_outage_returns_safe_binary_unavailable_before_parsing(
    client: TestClient, sink: RecordingSink, writer: RecordingAnalyticsWriter,
) -> None:
    class UnavailableVerifier:
        async def verify(self, token: SecretStr, audience: str, scope: str) -> TokenOwner:
            raise AccessTokenUnavailable("private verifier failure")

    assert isinstance(client.app, FastAPI)
    client.app.dependency_overrides[get_access_token_verifier] = UnavailableVerifier
    response = client.post("/v1/logs", content=b"\xffprivate", headers=headers())
    assert_binary_error(response, 503, 14, "Telemetry authentication is unavailable")
    assert not sink.batches
    assert not writer.batches


@pytest.mark.parametrize("signal", list(TelemetrySignal))
def test_sink_failure_returns_safe_binary_unavailable_before_analytics(
    config: AppConfig, writer: RecordingAnalyticsWriter, signal: TelemetrySignal
) -> None:
    sink = RecordingSink(unavailable=True)
    with receiver_client(config, sink, writer) as client:
        response = client.post(
            f"/v1/{signal.value}",
            content=export_request(signal).SerializeToString(),
            headers=headers(),
        )
    assert_binary_error(response, 503, 14, "Telemetry logging is unavailable")
    assert not writer.batches


@pytest.mark.parametrize("archive_enabled", [False, True])
def test_analytics_failure_returns_safe_binary_unavailable(
    config: AppConfig, sink: RecordingSink, archive_enabled: bool,
) -> None:
    writer = RecordingAnalyticsWriter(unavailable=True)
    with receiver_client(config, sink, writer, archive_enabled=archive_enabled) as client:
        response = client.post(
            "/v1/logs",
            content=export_request(TelemetrySignal.LOGS).SerializeToString(),
            headers=headers(),
        )
    assert_binary_error(response, 503, 14, "Telemetry analytics is unavailable")
    assert len(sink.batches) == 1


def test_binary_logs_are_normalized_into_analytics_dimensions(
    client: TestClient, writer: RecordingAnalyticsWriter
) -> None:
    response = client.post(
        "/v1/logs",
        content=export_request(TelemetrySignal.LOGS).SerializeToString(),
        headers=headers(),
    )
    assert response.status_code == 200
    assert len(writer.batches) == 1
    assert isinstance(writer.batches[0], LogWriteBatch)
    assert len(writer.batches[0].records) == 1
    assert {
        group.dimension: group.value.value
        for group in writer.batches[0].records[0].dimensions
    } == {
        LogDimension.SOURCE: "coding-agent",
        LogDimension.EVENT_NAME: "tool.called",
        LogDimension.SESSION_ID: "session-1",
        LogDimension.TOOL_NAME: "read-file",
        LogDimension.SEVERITY: "INFO",
    }


@pytest.mark.parametrize("signal", list(TelemetrySignal))
def test_all_signal_archive_preserves_binary_exports_without_stdout(
    config: AppConfig, sink: RecordingSink, writer: RecordingAnalyticsWriter, signal: TelemetrySignal,
) -> None:
    body = export_request(signal).SerializeToString() + b"\x98\x06\x01"
    with receiver_client(config, sink, writer, all_signals=True) as client:
        response = client.post(
            f"/v1/{signal.value}", content=gzip.compress(body), headers=headers("gzip"),
        )

    assert response.status_code == 200
    assert response.content == b""
    assert not sink.batches
    if signal == TelemetrySignal.LOGS:
        assert not writer.signals
        (archive,) = writer.batches
        assert isinstance(archive, ArchivedLogWriteBatch)
        assert len(archive.records) == 1
    else:
        assert not writer.batches
        (archive,) = writer.signals
        assert archive.signal == signal
    assert archive.raw_payload == body
    assert archive.encoding == "protobuf"
    assert archive.owner == OwnedLog(
        kind="owned", owner_id=analytics_owner_id(TELEMETRY_OWNER.issuer, TELEMETRY_OWNER.subject),
    )
    assert archive.received_at.tzinfo == timezone.utc


@pytest.mark.parametrize("signal", [TelemetrySignal.METRICS, TelemetrySignal.TRACES])
def test_signal_archive_failure_returns_safe_binary_unavailable(
    config: AppConfig, sink: RecordingSink, signal: TelemetrySignal,
) -> None:
    with receiver_client(config, sink, RecordingAnalyticsWriter(unavailable=True), all_signals=True) as client:
        response = client.post(
            f"/v1/{signal.value}", content=export_request(signal).SerializeToString(), headers=headers(),
        )

    assert_binary_error(response, 503, 14, "Telemetry analytics is unavailable")
    assert not sink.batches


@pytest.mark.parametrize("encoding", ["json", "protobuf"])
def test_archive_captures_exact_decompressed_body_and_normalization_receipt(
    config: AppConfig, sink: RecordingSink, writer: RecordingAnalyticsWriter,
    encoding: Literal["json", "protobuf"],
) -> None:
    if encoding == "protobuf":
        body = export_request(TelemetrySignal.LOGS).SerializeToString() + b"\x98\x06\x01"
        content_type = "application/x-protobuf"
    else:
        body = (
            b'{ "resourceLogs": [{"scopeLogs":[{"logRecords":[{'
            b'"attributes":[{"key":"skill.name","value":{"stringValue":"private-skill"}}]'
            b'}]}]}] }\n'
        )
        content_type = "application/json"

    with receiver_client(config, sink, writer, archive_enabled=True) as client:
        response = client.post(
            "/v1/logs",
            content=gzip.compress(body),
            headers={**headers("gzip"), "Content-Type": content_type},
        )

    assert response.status_code == 200
    (archive,) = writer.batches
    assert isinstance(archive, ArchivedLogWriteBatch)
    assert archive.raw_payload == body
    assert archive.encoding == encoding
    assert archive.owner == OwnedLog(
        kind="owned", owner_id=analytics_owner_id(TELEMETRY_OWNER.issuer, TELEMETRY_OWNER.subject),
    )
    assert archive.received_at.tzinfo == timezone.utc
    (record,) = archive.records
    assert record.owner == archive.owner
    assert record.occurred_at == archive.received_at


@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        ("/v1/logs", b"", 200),
        ("/v1/logs", b"\xff", 400),
        ("/v1/metrics", export_request(TelemetrySignal.METRICS).SerializeToString(), 200),
        ("/v1/traces", export_request(TelemetrySignal.TRACES).SerializeToString(), 200),
    ],
)
def test_archive_only_captures_valid_nonempty_log_exports(
    config: AppConfig, sink: RecordingSink, writer: RecordingAnalyticsWriter,
    path: str, body: bytes, status: int,
) -> None:
    with receiver_client(config, sink, writer, archive_enabled=True) as client:
        response = client.post(path, content=body, headers=headers())

    assert response.status_code == status
    assert not writer.batches
    assert not writer.signals
    if path != "/v1/logs":
        assert len(sink.batches) == 1
