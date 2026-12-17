from hashlib import sha256

from pydantic import ValidationError

from umbod.core.telemetry import TelemetrySignal
from umbod.core.telemetry.analytics import (
    AnalyticsLogRecord,
    ArchivedLogWriteBatch,
    ArchivedSignalBatch,
    LogDimension,
    LogWriteBatch,
    OwnedLog,
    PresentDimensionValue,
    TelemetryAnalyticsUnavailable,
)

from .values import to_microseconds


def validate_batch[T: ArchivedSignalBatch | ArchivedLogWriteBatch | LogWriteBatch](batch: T) -> T:
    try:
        return type(batch).model_validate(batch.model_dump(warnings=isinstance(batch, LogWriteBatch)))
    except ValidationError:
        raise TelemetryAnalyticsUnavailable("Telemetry analytics is unavailable") from None


class UnlinkedLogRows:
    pass


def log_rows(
    records: tuple[AnalyticsLogRecord, ...], link: int | UnlinkedLogRows,
) -> list[tuple[int | str | None, ...]]:
    batch_id = link if isinstance(link, int) else None
    rows = []
    for index, record in enumerate(records):
        dimensions = {
            group.dimension: group.value.value
            for group in record.dimensions
            if isinstance(group.value, PresentDimensionValue) and "\x00" not in group.value.value
        }
        rows.append(
            (
                to_microseconds(record.occurred_at),
                record.owner.owner_id
                if isinstance(record.owner, OwnedLog)
                else None,
                *(dimensions.get(dimension) for dimension in LogDimension),
                record.normalization.model_dump_json()
                if record.normalization.kind == "normalized"
                else None,
                batch_id,
                index if batch_id is not None else None,
            )
        )
    return rows


def raw_row(batch: ArchivedLogWriteBatch | ArchivedSignalBatch) -> tuple[bytes, str, int, str | None, str, str]:
    return (
        batch.raw_payload,
        batch.encoding,
        to_microseconds(batch.received_at),
        batch.owner.owner_id if isinstance(batch.owner, OwnedLog) else None,
        batch.signal.value if isinstance(batch, ArchivedSignalBatch) else TelemetrySignal.LOGS.value,
        sha256(batch.raw_payload).hexdigest(),
    )
