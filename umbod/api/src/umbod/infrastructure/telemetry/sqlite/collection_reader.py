from umbod.core.activity.collection import CollectionQuery, ReceiptBucket

from ..collection_queries import receipt_buckets, receipt_query
from .database import SqliteAnalyticsRuntime


class SqliteCollectionReader:
    def __init__(self, runtime: SqliteAnalyticsRuntime) -> None:
        self._runtime = runtime

    async def read_collection(self, query: CollectionQuery) -> tuple[ReceiptBucket, ...]:
        async with self._runtime.connection() as connection:
            statement, parameters = receipt_query(query, "?", "?", self._runtime.archive_cutoff_us())
            async with connection.execute(statement, parameters) as cursor:
                return receipt_buckets(await cursor.fetchall())
