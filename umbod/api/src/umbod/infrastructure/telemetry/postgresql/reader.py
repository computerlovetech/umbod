from umbod.core.telemetry.reporting import OwnerScope
from umbod.core.telemetry.reporting.projection import ReportProjection

from ..usage_report import POSTGRESQL_USAGE, projection_parameters, read_projection
from .database import PostgreSQLAnalyticsRuntime


class PostgreSQLAnalyticsReader:
    def __init__(self, runtime: PostgreSQLAnalyticsRuntime) -> None:
        self._runtime = runtime

    async def projection(self, owner: OwnerScope, watermark: int) -> ReportProjection:
        parameters = projection_parameters(owner, watermark)
        async with self._runtime.transaction(snapshot=True) as connection:
            async with connection.cursor(name="personal_projection") as cursor:
                await cursor.execute(POSTGRESQL_USAGE, parameters)
                return await read_projection(owner, cursor)
