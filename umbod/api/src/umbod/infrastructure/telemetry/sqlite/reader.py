from umbod.core.telemetry.analytics import LogCountQuery, LogCountResult
from umbod.core.telemetry.reporting import OwnerScope
from umbod.core.telemetry.reporting.projection import ReportProjection

from ..log_counts import count_result, count_statement, validated_query
from ..usage_report import SQLITE_USAGE, projection_parameters, read_projection
from .database import SqliteAnalyticsRuntime


class SqliteAnalyticsReader:
    def __init__(self, runtime: SqliteAnalyticsRuntime) -> None:
        self._runtime = runtime

    async def projection(self, owner: OwnerScope, watermark: int) -> ReportProjection:
        parameters = projection_parameters(owner, watermark)
        async with self._runtime.connection() as connection:
            async with connection.execute(SQLITE_USAGE, parameters) as cursor:
                return await read_projection(owner, cursor)

    async def count_logs(self, query: LogCountQuery) -> LogCountResult:
        query = validated_query(query)
        async with self._runtime.connection() as connection:
            statement, parameters = count_statement(query, dialect="sqlite")
            async with connection.execute(statement, parameters) as cursor:
                return count_result(query, await cursor.fetchall())
