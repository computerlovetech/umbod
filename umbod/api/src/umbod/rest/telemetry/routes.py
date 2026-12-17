from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from umbod.config import OtlpReceiverConfig
from umbod.core.signals import SignalPublisher
from umbod.core.telemetry import TelemetryExport, TelemetrySignal, TelemetrySink, TelemetryUnavailable
from umbod.core.telemetry.analytics import (
    ArchivedLogWriteBatch,
    ArchivedSignalBatch,
    LogOwnership,
    TelemetryAnalyticsUnavailable,
    TelemetryAnalyticsWriter,
)
from umbod.rest.telemetry.body import read_export_body
from umbod.rest.telemetry.dependencies import (
    export_authentication_dependency,
    get_analytics_writer,
    get_raw_archive_all_signals,
    get_raw_archive_enabled,
    get_receiver_config,
    get_telemetry_sink,
)
from umbod.rest.telemetry.errors import TelemetryHttpError
from umbod.rest.telemetry.normalization import normalize_analytics_logs
from umbod.rest.telemetry.observations import AcceptedCollectorLogs, get_accepted_logs_publisher
from umbod.rest.telemetry.outages import CollectorOutage, CollectorOutageCause, get_collector_outage_publisher
from umbod.rest.telemetry.responses import (
    JSON_MEDIA_TYPE,
    PROTOBUF_MEDIA_TYPE,
    export_media_type,
    export_success_response,
)
from umbod.rest.telemetry.validation import parse_export, parse_protobuf_export

router = APIRouter(prefix="/v1")


@dataclass(frozen=True, slots=True)
class ReceivedExport:
    batch: TelemetryExport = field(repr=False)
    body: bytes = field(repr=False)
    media_type: str
    owner: LogOwnership
    received_at: datetime

    @property
    def encoding(self) -> Literal["protobuf", "json"]:
        return "protobuf" if self.media_type == PROTOBUF_MEDIA_TYPE else "json"


@dataclass(frozen=True, slots=True)
class ExportDelivery:
    config: OtlpReceiverConfig
    sink: TelemetrySink
    writer: TelemetryAnalyticsWriter
    outages: SignalPublisher[CollectorOutage]
    archive_logs: bool
    archive_all: bool

    async def receive(self, signal: TelemetrySignal, request: Request, owner: LogOwnership) -> ReceivedExport:
        received_at = datetime.now(UTC)
        media_type = export_media_type(request)
        if media_type not in {JSON_MEDIA_TYPE, PROTOBUF_MEDIA_TYPE}:
            raise TelemetryHttpError(415, "Unsupported telemetry media type")
        body = await read_export_body(request, self.config.max_request_bytes)
        parser = parse_protobuf_export if media_type == PROTOBUF_MEDIA_TYPE else parse_export
        batch = parser(signal, body)
        export = ReceivedExport(batch, body, media_type, owner, received_at)
        if not self.archive_all:
            self._deliver_to_sink(batch)
        if batch.item_count:
            try:
                await self._persist(export)
            except TelemetryAnalyticsUnavailable:
                self.outages.send(CollectorOutage(signal, CollectorOutageCause.ANALYTICS_UNAVAILABLE))
                raise TelemetryHttpError(503, "Telemetry analytics is unavailable") from None
        return export

    def _deliver_to_sink(self, batch: TelemetryExport) -> None:
        try:
            self.sink.export(batch)
        except TelemetryUnavailable:
            self.outages.send(CollectorOutage(batch.signal, CollectorOutageCause.STDOUT_UNAVAILABLE))
            raise TelemetryHttpError(503, "Telemetry logging is unavailable") from None

    async def _persist(self, export: ReceivedExport) -> None:
        signal = export.batch.signal
        if signal is TelemetrySignal.LOGS:
            normalized = normalize_analytics_logs(export.batch.payload, export.received_at, export.owner)
            batch = ArchivedLogWriteBatch(
                raw_payload=export.body,
                encoding=export.encoding,
                received_at=export.received_at,
                owner=export.owner,
                records=normalized.records,
            ) if self.archive_logs or self.archive_all else normalized
            await self.writer.append_logs(batch)
        elif self.archive_all:
            await self.writer.append_signal(ArchivedSignalBatch(
                signal=signal,
                raw_payload=export.body,
                encoding=export.encoding,
                received_at=export.received_at,
                owner=export.owner,
            ))


def get_export_delivery(
    config: Annotated[OtlpReceiverConfig, Depends(get_receiver_config)],
    sink: Annotated[TelemetrySink, Depends(get_telemetry_sink)],
    writer: Annotated[TelemetryAnalyticsWriter, Depends(get_analytics_writer)],
    outages: Annotated[SignalPublisher[CollectorOutage], Depends(get_collector_outage_publisher)],
    archive_logs: Annotated[bool, Depends(get_raw_archive_enabled)],
    archive_all: Annotated[bool, Depends(get_raw_archive_all_signals)],
) -> ExportDelivery:
    return ExportDelivery(config, sink, writer, outages, archive_logs, archive_all)


@router.post("/logs")
async def receive_logs(
    request: Request,
    owner: Annotated[LogOwnership, Depends(export_authentication_dependency(TelemetrySignal.LOGS))],
    delivery: Annotated[ExportDelivery, Depends(get_export_delivery)],
    accepted_logs: Annotated[SignalPublisher[AcceptedCollectorLogs], Depends(get_accepted_logs_publisher)],
) -> Response:
    export = await delivery.receive(TelemetrySignal.LOGS, request, owner)
    accepted_logs.send(AcceptedCollectorLogs(export.batch.item_count))
    return export_success_response(export.media_type)


@router.post("/metrics")
async def receive_metrics(
    request: Request,
    owner: Annotated[LogOwnership, Depends(export_authentication_dependency(TelemetrySignal.METRICS))],
    delivery: Annotated[ExportDelivery, Depends(get_export_delivery)],
) -> Response:
    export = await delivery.receive(TelemetrySignal.METRICS, request, owner)
    return export_success_response(export.media_type)


@router.post("/traces")
async def receive_traces(
    request: Request,
    owner: Annotated[LogOwnership, Depends(export_authentication_dependency(TelemetrySignal.TRACES))],
    delivery: Annotated[ExportDelivery, Depends(get_export_delivery)],
) -> Response:
    export = await delivery.receive(TelemetrySignal.TRACES, request, owner)
    return export_success_response(export.media_type)
