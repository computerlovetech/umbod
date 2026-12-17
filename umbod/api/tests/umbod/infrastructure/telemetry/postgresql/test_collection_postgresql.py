import pytest

from tests.umbod.infrastructure.telemetry.collection_contract import INSERT, assert_retained_collection, receipt_rows
from umbod.infrastructure.telemetry.postgresql.database import PostgreSQLAnalyticsRuntime


@pytest.mark.asyncio
async def test_postgresql_collection_only_counts_retained_owned_receipts(pg_runtime: PostgreSQLAnalyticsRuntime) -> None:
    async with pg_runtime.connection() as connection, connection.cursor() as cursor:
        await cursor.execute("SELECT clock_timestamp() AS now")
        row = await cursor.fetchone()
        assert row is not None
        now = row["now"]
        await cursor.executemany(INSERT.replace("?", "%s"), receipt_rows(now))
    await assert_retained_collection(pg_runtime.create_collection_reader(), now)
