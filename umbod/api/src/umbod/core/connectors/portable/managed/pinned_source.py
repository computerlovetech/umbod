from dataclasses import dataclass, field
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from umbod.core.persistence import AllFields, AllOf, Database, Equals, Query, Unordered

from ..drafts.schema import REVISION_DRAFT_ID, REVISION_ID, REVISION_TABLE
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .schema import CONNECTOR_ID, MANAGED_CONNECTOR_TABLE


@dataclass(frozen=True, slots=True)
class PinnedPortableSource:
    source: str = field(repr=False)
    source_sha256: str


class PinnedPortableSourceUnavailable(Exception):
    pass


class PinnedPortableSourceReader(Protocol):
    async def read_pinned_source(self, connector_id: UUID) -> PinnedPortableSource: ...


class DatabasePinnedPortableSourceReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read_pinned_source(self, connector_id: UUID) -> PinnedPortableSource:
        try:
            async with self._database.read_session() as session:
                managed = await session.find_one(
                    MANAGED_CONNECTOR_TABLE,
                    Query(Equals(CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
                )
                if managed is None:
                    raise ManagedConnectorNotFound()
                revision = await session.find_one(
                    REVISION_TABLE,
                    Query(
                        AllOf((Equals(REVISION_DRAFT_ID, managed.draft_id), Equals(REVISION_ID, managed.revision_id))),
                        AllFields(),
                        Unordered(),
                    ),
                )
            if revision is None or revision.source_sha256 != managed.source_sha256:
                raise PinnedPortableSourceUnavailable()
            if sha256(revision.source.encode("utf-8")).hexdigest() != managed.source_sha256:
                raise PinnedPortableSourceUnavailable()
            return PinnedPortableSource(revision.source, revision.source_sha256)
        except (ManagedConnectorNotFound, PinnedPortableSourceUnavailable):
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None
