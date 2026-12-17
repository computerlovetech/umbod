import asyncio
import gzip
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from starlette.types import Message, Receive, Scope, Send

from umbod.config import AppConfig, OtlpReceiverConfig
from umbod.core.personal_access_tokens import TokenOwner
from umbod.core.signals import Signal
from umbod.core.telemetry import TelemetryExport, TelemetrySignal
from umbod.core.telemetry.analytics import (
    ArchivedLogWriteBatch,
    ArchivedSignalBatch,
    LogAppendBatch,
    LogOwnership,
    OwnedLog,
    TelemetryAnalyticsUnavailable,
    UnownedLog,
    analytics_owner_id,
)
from umbod.infrastructure import install_telemetry_receiver
from umbod.rest.telemetry.dependencies import get_analytics_writer, get_raw_archive_all_signals, get_raw_archive_enabled, get_telemetry_sink
from umbod.rest.telemetry.outages import CollectorOutage, CollectorOutageCause, get_collector_outage_publisher
from umbod.rest.telemetry.token_authentication import get_telemetry_token_verifier

pytestmark = pytest.mark.asyncio

OWNER = TokenOwner(issuer="https://issuer.example.test", subject="alice")
RESOURCE = b'"resource":{"attributes":[{"key":"user.id","value":{"stringValue":"mallory"}}]},'
EXPORTS = {
    TelemetrySignal.LOGS: b'{ "resourceLogs":[{' + RESOURCE + b'"scopeLogs":[{"logRecords":[{"severityText":"INFO"}]}]}]}\n',
    TelemetrySignal.METRICS: b'{ "resourceMetrics":[{' + RESOURCE + (
        b'"scopeMetrics":[{"metrics":[{"name":"tokens","gauge":{"dataPoints":[{"asInt":"3"}]}}]}]}]}\n'
    ),
    TelemetrySignal.TRACES: b'{ "resourceSpans":[{' + RESOURCE + (
        b'"scopeSpans":[{"spans":[{"name":"private-operation","traceId":"1234567890abcdef1234567890abcdef",'
        b'"spanId":"1234567890abcdef"}]}]}]}\n'
    ),
}


class PersonalTokenVerifier:
    async def verify(self, token: SecretStr) -> TokenOwner:
        assert token.get_secret_value() == "umbod_pat_alice"
        return OWNER


class ArchiveRecorder:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.writes: list[ArchivedSignalBatch | ArchivedLogWriteBatch] = []
        self.outages: list[CollectorOutage] = []
        self.unavailable = False

    def export(self, batch: TelemetryExport) -> None:
        raise AssertionError("Raw telemetry must not be sent to stdout")

    async def append_logs(self, batch: LogAppendBatch) -> None:
        assert isinstance(batch, ArchivedLogWriteBatch)
        await self._store(batch)

    async def append_signal(self, batch: ArchivedSignalBatch) -> None:
        await self._store(batch)

    async def _store(self, batch: ArchivedSignalBatch | ArchivedLogWriteBatch) -> None:
        self.events.append("started")
        await asyncio.sleep(0)
        if self.unavailable:
            raise TelemetryAnalyticsUnavailable("private database path ingestion-secret")
        self.writes.append(batch)
        self.events.append("stored")


@pytest.fixture
def archive() -> ArchiveRecorder:
    return ArchiveRecorder()


@pytest.fixture
def transport(archive: ArchiveRecorder) -> ASGITransport:
    app = FastAPI()
    install_telemetry_receiver(app, AppConfig(
        otlp_receiver=OtlpReceiverConfig(enabled=True, bearer_token="ingestion-secret"),
    ))

    def enable_capture() -> bool:
        return True

    app.dependency_overrides[get_raw_archive_enabled] = enable_capture
    app.dependency_overrides[get_raw_archive_all_signals] = enable_capture

    def recorder() -> ArchiveRecorder:
        return archive

    app.dependency_overrides[get_analytics_writer] = recorder
    app.dependency_overrides[get_telemetry_sink] = recorder
    app.dependency_overrides[get_telemetry_token_verifier] = PersonalTokenVerifier
    publisher = app.dependency_overrides[get_collector_outage_publisher]()
    assert isinstance(publisher, Signal)
    publisher.connect("test.archive", archive.outages.append)

    async def observe_response(scope: Scope, receive: Receive, send: Send) -> None:
        async def record_start(message: Message) -> None:
            if message["type"] == "http.response.start":
                archive.events.append("response")
            await send(message)

        await app(scope, receive, record_start)

    return ASGITransport(app=observe_response)


@pytest.mark.parametrize("signal", list(TelemetrySignal))
@pytest.mark.parametrize("token,owner", [
    ("ingestion-secret", UnownedLog(kind="unowned")),
    ("umbod_pat_alice", OwnedLog(kind="owned", owner_id=analytics_owner_id(OWNER.issuer, OWNER.subject))),
])
async def test_success_follows_storage_of_exact_json_with_authenticated_owner(
    transport: ASGITransport, archive: ArchiveRecorder, signal: TelemetrySignal, token: str, owner: LogOwnership,
) -> None:
    body = EXPORTS[signal]
    before = datetime.now(timezone.utc)
    async with AsyncClient(transport=transport, base_url="http://collector") as client:
        response = await client.post(
            f"/v1/{signal.value}", content=gzip.compress(body),
            headers={
                "Authorization": f"Bearer {token}", "Content-Type": "application/json",
                "Content-Encoding": "gzip", "X-Owner-Id": "mallory",
            },
        )

    assert response.status_code == 200
    assert archive.events == ["started", "stored", "response"]
    assert not archive.outages
    (batch,) = archive.writes
    assert batch.raw_payload == body
    assert batch.encoding == "json"
    assert before <= batch.received_at <= datetime.now(timezone.utc)
    assert batch.owner == owner
    if signal == TelemetrySignal.LOGS:
        assert isinstance(batch, ArchivedLogWriteBatch)
        (record,) = batch.records
        assert record.owner == owner
    else:
        assert isinstance(batch, ArchivedSignalBatch)
        assert batch.signal == signal


@pytest.mark.parametrize("signal", list(TelemetrySignal))
async def test_archive_failure_reports_only_the_affected_signal_and_returns_safe_unavailable(
    transport: ASGITransport, archive: ArchiveRecorder, signal: TelemetrySignal,
) -> None:
    archive.unavailable = True
    async with AsyncClient(transport=transport, base_url="http://collector") as client:
        response = await client.post(
            f"/v1/{signal.value}", content=EXPORTS[signal],
            headers={"Authorization": "Bearer ingestion-secret", "Content-Type": "application/json"},
        )

    assert response.status_code == 503
    assert response.json() == {"code": 14, "message": "Telemetry analytics is unavailable"}
    assert archive.events == ["started", "response"]
    assert archive.outages == [CollectorOutage(signal, CollectorOutageCause.ANALYTICS_UNAVAILABLE)]


@pytest.mark.parametrize("signal", list(TelemetrySignal))
@pytest.mark.parametrize("media_type,body,status", [
    ("application/json", b"{}", 200),
    ("application/json", b"{", 400),
    ("application/x-protobuf", b"", 200),
    ("application/x-protobuf", b"\xff", 400),
])
async def test_empty_and_malformed_exports_never_reach_storage(
    transport: ASGITransport, archive: ArchiveRecorder, signal: TelemetrySignal,
    media_type: str, body: bytes, status: int,
) -> None:
    async with AsyncClient(transport=transport, base_url="http://collector") as client:
        response = await client.post(
            f"/v1/{signal.value}", content=body,
            headers={"Authorization": "Bearer ingestion-secret", "Content-Type": media_type},
        )

    assert response.status_code == status
    assert archive.events == ["response"]
    assert not archive.outages
