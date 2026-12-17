from datetime import datetime, timedelta, timezone

import pytest

from umbod.core.telemetry.analytics import (
    BucketWidth,
    DimensionFilter,
    FixedTimeBuckets,
    InstanceScope,
    LogCountQuery,
    LogDimension,
    MissingDimensionValue,
    NoTimeBuckets,
    OwnersScope,
    PresentDimensionValue,
    TimeBucket,
    TimeRange,
)
from umbod.infrastructure.telemetry.postgresql.database import PostgreSQLAnalyticsRuntime
from umbod.infrastructure.telemetry.postgresql.reader import PostgreSQLAnalyticsReader

pytestmark = pytest.mark.asyncio

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_WINDOW = TimeRange(start=_EPOCH - timedelta(microseconds=1), end=_EPOCH + timedelta(microseconds=1))


async def test_count_paginates_missing_before_empty_within_pre_epoch_bucket(
    pg_runtime: PostgreSQLAnalyticsRuntime,
) -> None:
    async with pg_runtime.connection() as connection:
        await connection.execute("""
            INSERT INTO analytics_logs (occurred_at_us, owner_id, source, tool_name) VALUES
            (-1, 'owner', 'codex', NULL), (-1, 'owner', 'codex', ''),
            (-1, 'owner', 'cli', ''), (0, 'owner', 'cli', NULL),
            (-1, 'Owner', 'codex', NULL), (-1, NULL, 'codex', NULL),
            (-1, 'owner', 'Codex', NULL), (1, 'owner', 'cli', NULL)
        """)
    reader = PostgreSQLAnalyticsReader(pg_runtime)
    query = LogCountQuery(
        scope=OwnersScope(kind='owners', owner_ids=('owner',)),
        time_range=_WINDOW,
        filters=(DimensionFilter(dimension=LogDimension.SOURCE, values=('codex', 'cli')),),
        group_by=(LogDimension.TOOL_NAME,),
        bucketing=FixedTimeBuckets(kind='fixed', width=BucketWidth.MINUTE),
        pagination={'limit': 2, 'offset': 0},
    )

    first = await reader.count_logs(query)
    second = await reader.count_logs(query.model_copy(update={
        'pagination': query.pagination.model_copy(update={'offset': 2}),
    }))

    assert first.has_more and not second.has_more
    assert [row.count for row in (*first.rows, *second.rows)] == [1, 2, 1]
    assert first.rows[0].groups[0].value == MissingDimensionValue(kind='missing')
    assert first.rows[1].groups[0].value == PresentDimensionValue(kind='present', value='')
    assert first.rows[0].bucket == TimeBucket(kind='bucket', start=_EPOCH - timedelta(minutes=1))
    assert second.rows[0].bucket == TimeBucket(kind='bucket', start=_EPOCH)


async def test_empty_instance_has_one_zero_total(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    result = await PostgreSQLAnalyticsReader(pg_runtime).count_logs(LogCountQuery(
        scope=InstanceScope(kind='instance'), time_range=_WINDOW, filters=(), group_by=(),
        bucketing=NoTimeBuckets(kind='none'), pagination={'limit': 1, 'offset': 0},
    ))

    assert [row.count for row in result.rows] == [0]
    assert not result.has_more
