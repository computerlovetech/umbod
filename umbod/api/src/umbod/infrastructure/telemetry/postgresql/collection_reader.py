from umbod.core.activity.collection import CollectionQuery, ReceiptBucket

from ..collection_queries import receipt_buckets, receipt_query
from .database import PostgreSQLAnalyticsRuntime


class PostgreSQLCollectionReader:
    def __init__(self, runtime: PostgreSQLAnalyticsRuntime) -> None:
        self._runtime = runtime

    async def read_collection(self, query: CollectionQuery) -> tuple[ReceiptBucket, ...]:
        async with self._runtime.connection() as connection:
            statement, parameters = receipt_query(
                query, "%s", "(SELECT (extract(epoch FROM clock_timestamp()) * 1000000)::bigint "
                "- %s::numeric * 86400000000)", self._runtime.retention_days,
            )
            cursor = await connection.execute(statement, parameters)
            return receipt_buckets(await cursor.fetchall())
