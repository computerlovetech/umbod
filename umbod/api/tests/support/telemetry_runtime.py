import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from pydantic import BaseModel, ConfigDict, ValidationError

from umbod.core.persistence import (
    AllFields,
    Database,
    Field,
    GeneratedIntegerKeyInsertCommand,
    IntegerCodec,
    NoFilter,
    NonReusingIntegerKeyCodec,
    OrderBy,
    PersistenceReadiness,
    PydanticJsonCodec,
    Query,
    RowCodec,
    Table,
    TableIdentity,
    TransactionMode,
)
from umbod.core.telemetry import TelemetryExport
from umbod.core.telemetry.analytics import (
    AnalyticsLogRecord,
    ArchivedLogWriteBatch,
    ArchivedSignalBatch,
    LogAppendBatch,
    LogWriteBatch,
    OwnedLog,
    TelemetryAnalyticsUnavailable,
    TelemetryAnalyticsWriter,
)
from umbod.core.telemetry.genai import Activity, Evidence, Harness, map_log
from umbod.core.telemetry.normalization import NormalizedLogRecord
from umbod.core.telemetry.normalization.mapping import text
from umbod.core.telemetry.reporting import OwnerScope
from umbod.core.telemetry.reporting.projection import ReportProjection


class RecordingTelemetrySink:
    def __init__(self) -> None:
        self.batches: list[TelemetryExport] = []

    def export(self, batch: TelemetryExport) -> None:
        self.batches.append(batch)


class _LogRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence: int
    record: AnalyticsLogRecord


class _LogKey(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence: int


_IDENTITY = TableIdentity("_test_telemetry_analytics_logs")
_SEQUENCE = Field[_LogRow, int](_IDENTITY, "sequence", IntegerCodec())
_RECORD = Field[_LogRow, AnalyticsLogRecord](
    _IDENTITY, "record", PydanticJsonCodec(AnalyticsLogRecord)
)
_TABLE = Table(
    _IDENTITY,
    RowCodec(_LogRow, cast(tuple[Field[_LogRow, object], ...], (_SEQUENCE, _RECORD))),
    NonReusingIntegerKeyCodec(
        _LogKey, cast(tuple[Field[_LogRow, object], ...], (_SEQUENCE,))
    ),
)


class InMemoryTelemetryAnalyticsRuntime:
    def __init__(self, database: Database, readiness: PersistenceReadiness) -> None:
        self._database = database
        self._readiness = readiness
        self._lock = asyncio.Lock()
        self._closed = False
        self._ready = False

    @asynccontextmanager
    async def operation(self) -> AsyncIterator[Database]:
        async with self._lock:
            if self._closed:
                raise TelemetryAnalyticsUnavailable("Telemetry analytics is unavailable")
            try:
                if not self._ready:
                    await self._readiness.ensure_ready()
                    await self._database.ensure_schema(
                        (cast(Table[BaseModel, BaseModel], _TABLE),)
                    )
                    self._ready = True
                yield self._database
            except (OSError, RuntimeError, ValueError, TypeError, OverflowError):
                raise TelemetryAnalyticsUnavailable(
                    "Telemetry analytics is unavailable"
                ) from None

    async def ensure_ready(self) -> None:
        async with self.operation():
            pass

    async def shutdown(self) -> None:
        async with self._lock:
            self._closed = True

    def create_reader(self) -> "_Reader":
        return _Reader(self)

    def create_writer(self) -> TelemetryAnalyticsWriter:
        return _Writer(self)


class _Writer:
    def __init__(self, runtime: InMemoryTelemetryAnalyticsRuntime) -> None:
        self._runtime = runtime

    async def append_signal(self, batch: ArchivedSignalBatch) -> None:
        raise TelemetryAnalyticsUnavailable("Telemetry archiving is unavailable")

    async def append_logs(self, batch: LogAppendBatch) -> None:
        if isinstance(batch, ArchivedLogWriteBatch):
            raise TelemetryAnalyticsUnavailable("Telemetry archiving is unavailable")
        try:
            validated = LogWriteBatch.model_validate(batch.model_dump())
        except ValidationError:
            raise TelemetryAnalyticsUnavailable(
                "Telemetry analytics is unavailable"
            ) from None
        async with self._runtime.operation() as database:
            async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
                for record in validated.records:
                    await session.insert_generated_integer_key(
                        _TABLE,
                        GeneratedIntegerKeyInsertCommand(
                            _LogRow(sequence=0, record=record), _SEQUENCE
                        ),
                    )


class _Reader:
    def __init__(self, runtime: InMemoryTelemetryAnalyticsRuntime) -> None:
        self._runtime = runtime

    async def records(self) -> tuple[AnalyticsLogRecord, ...]:
        async with self._runtime.operation() as database:
            selection: Query[_LogRow, _LogRow] = Query(
                filter=NoFilter(),
                projection=AllFields(),
                ordering=OrderBy(
                    cast(tuple[Field[_LogRow, object], ...], (_SEQUENCE,))
                ),
            )
            async with database.read_session() as session:
                rows = await session.find_many(_TABLE, selection)
            return tuple(row.record for row in rows)

    async def projection(self, owner: OwnerScope, watermark: int) -> ReportProjection:
        records = (await self.records())[:watermark]
        activities: list[Activity] = []
        for index, record in enumerate(records):
            if not isinstance(record.owner, OwnedLog) or not owner.includes(record.owner.owner_id):
                continue
            normalized = record.normalization
            if not isinstance(normalized, NormalizedLogRecord):
                continue
            source = normalized.source
            service = text(source.service) or "unknown"
            evidence = Evidence(
                owner=record.owner.owner_id,
                instance="",
                harness=Harness(service, service, "", text(source.service_version)),
                receipt_id=str(index),
                position=0,
                receipt_ns=normalized.timestamps.receipt_ns,
                resource_schema_url=text(source.resource_schema_url),
                scope_schema_url=text(source.scope_schema_url),
            )
            activity = map_log(evidence, normalized)
            if isinstance(activity, Activity):
                activities.append(activity)
        return ReportProjection(tuple(activities), (), len(records), str(len(records)))
