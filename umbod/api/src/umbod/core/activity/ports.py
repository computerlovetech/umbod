from typing import Protocol, runtime_checkable

from .collection import CollectionQuery, ReceiptBucket


class CollectionReader(Protocol):
    async def read_collection(self, query: CollectionQuery) -> tuple[ReceiptBucket, ...]: ...


@runtime_checkable
class CollectionReaderProvider(Protocol):
    def create_collection_reader(self) -> CollectionReader: ...
