from collections.abc import Sequence
from typing import Any, Literal, Protocol

from pydantic import ValidationError

from umbod.core.telemetry.analytics import (
    BucketWidth,
    DimensionGroup,
    FixedTimeBuckets,
    LogCountQuery,
    LogCountResult,
    LogCountRow,
    LogDimension,
    MissingDimensionValue,
    OwnersScope,
    PresentDimensionValue,
    TimeBucket,
    TelemetryAnalyticsUnavailable,
    Unbucketed,
)

from .values import from_microseconds, to_microseconds

IDENTIFIERS = {dimension: dimension.value for dimension in LogDimension}
WIDTHS = {
    BucketWidth.MINUTE: 60000000,
    BucketWidth.HOUR: 3600000000,
    BucketWidth.DAY: 86400000000,
}


class NamedRow(Protocol):
    def __getitem__(self, key: str, /) -> Any: ...


def validated_query(query: LogCountQuery) -> LogCountQuery:
    try:
        return LogCountQuery.model_validate(query.model_dump())
    except ValidationError:
        raise TelemetryAnalyticsUnavailable("Telemetry analytics is unavailable") from None


def count_statement(
    query: LogCountQuery, *, dialect: Literal["sqlite", "postgresql"]
) -> tuple[str, list[int | str]]:
    marker, modulo, collation = (
        ("?", "%", " COLLATE BINARY") if dialect == "sqlite" else ("%s", "%%", "")
    )
    columns = []
    if isinstance(query.bucketing, FixedTimeBuckets):
        width = WIDTHS[query.bucketing.width]
        columns.append(
            f"occurred_at_us - ((occurred_at_us {modulo} {width} + {width}) {modulo} {width}) AS bucket"
        )
    columns.extend(
        f"{IDENTIFIERS[dimension]}{collation} AS {IDENTIFIERS[dimension]}"
        for dimension in query.group_by
    )
    predicates = [f"occurred_at_us >= {marker}", f"occurred_at_us < {marker}"]
    parameters: list[int | str] = [
        to_microseconds(query.time_range.start),
        to_microseconds(query.time_range.end),
    ]
    filters = [(IDENTIFIERS[item.dimension], item.values) for item in query.filters]
    if isinstance(query.scope, OwnersScope):
        filters.append(("owner_id", query.scope.owner_ids))
    for name, values in filters:
        if dialect == "postgresql":
            values = tuple(value for value in values if "\x00" not in value)
            if not values:
                predicates.append("FALSE")
                continue
        markers = ", ".join(marker for _ in values)
        predicates.append(f"{name}{collation} IN ({markers})")
        parameters.extend(values)
    selection = ", ".join([*columns, "COUNT(*) AS total"])
    statement = f"SELECT {selection} FROM analytics_logs WHERE " + " AND ".join(predicates)
    if columns:
        positions = [str(index + 1) for index in range(len(columns))]
        statement += " GROUP BY " + ", ".join(positions)
        statement += " ORDER BY " + ", ".join(f"{p} NULLS FIRST" for p in positions)
    statement += f" LIMIT {marker} OFFSET {marker}"
    parameters.extend((query.pagination.limit + 1, query.pagination.offset))
    return statement, parameters


def count_result(query: LogCountQuery, records: Sequence[NamedRow]) -> LogCountResult:
    limit = query.pagination.limit
    return LogCountResult(
        rows=tuple(_count_row(query, record) for record in records[:limit]),
        has_more=len(records) > limit,
    )


def _count_row(query: LogCountQuery, record: NamedRow) -> LogCountRow:
    return LogCountRow(
        groups=tuple(
            DimensionGroup(
                dimension=dimension,
                value=MissingDimensionValue(kind="missing")
                if record[dimension.value] is None
                else PresentDimensionValue(kind="present", value=record[dimension.value]),
            )
            for dimension in query.group_by
        ),
        count=record["total"],
        bucket=TimeBucket(kind="bucket", start=from_microseconds(record["bucket"]))
        if isinstance(query.bucketing, FixedTimeBuckets)
        else Unbucketed(kind="none"),
    )
