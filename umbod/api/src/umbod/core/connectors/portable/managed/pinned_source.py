from dataclasses import dataclass, field
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from umbod.core.persistence import AllFields, Database, Equals, Query, ReadSession, Unordered

from ..drafts import DraftReceipt
from ..drafts.queries import revision_filter
from ..drafts.schema import REVISION_TABLE
from .catalog_models import ManagedToolInventoryAvailable
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .schema import (
    ACTIVE_REVISION_CONNECTOR_ID,
    CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_TOOL_CATALOG_CONNECTOR_ID,
    MANAGED_TOOL_CATALOG_TABLE,
    ManagedActiveRevision,
    ManagedConnectorRow,
    ManagedToolDescriptions,
)


@dataclass(frozen=True, slots=True)
class PinnedPortableSource:
    source: str = field(repr=False)
    source_sha256: str


@dataclass(frozen=True, slots=True)
class EffectivePortablePin:
    revision: DraftReceipt
    profile_id: str


@dataclass(frozen=True, slots=True)
class PinnedPortableBundle:
    pin: EffectivePortablePin
    source: PinnedPortableSource
    inventory: ManagedToolInventoryAvailable


class PinnedPortableSourceUnavailable(Exception):
    pass


class PinnedPortableBundleReader(Protocol):
    async def read_pinned_source(self, connector_id: UUID) -> PinnedPortableSource: ...

    async def read_pinned_bundle(self, connector_id: UUID) -> PinnedPortableBundle: ...


async def read_managed_connector(session: ReadSession, connector_id: UUID) -> ManagedConnectorRow:
    managed = await session.find_one(
        MANAGED_CONNECTOR_TABLE, Query(Equals(CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
    )
    if managed is None:
        raise ManagedConnectorNotFound()
    return managed


async def read_active_revision(session: ReadSession, connector_id: str) -> ManagedActiveRevision | None:
    return await session.find_one(
        MANAGED_ACTIVE_REVISION_TABLE,
        Query(Equals(ACTIVE_REVISION_CONNECTOR_ID, connector_id), AllFields(), Unordered()),
    )


async def read_effective_pin_metadata(session: ReadSession, managed: ManagedConnectorRow) -> EffectivePortablePin:
    active = await read_active_revision(session, managed.connector_id)
    pin = managed if active is None else active
    receipt = DraftReceipt(UUID(managed.draft_id), UUID(pin.revision_id), pin.source_sha256)
    return EffectivePortablePin(receipt, pin.profile_id)


async def read_effective_pin(
    session: ReadSession, managed: ManagedConnectorRow,
) -> tuple[EffectivePortablePin, PinnedPortableSource]:
    pin = await read_effective_pin_metadata(session, managed)
    return pin, await read_pinned_revision(session, pin.revision)


async def read_pinned_revision(session: ReadSession, receipt: DraftReceipt) -> PinnedPortableSource:
    revision = await session.find_one(
        REVISION_TABLE,
        Query(revision_filter(str(receipt.draft_id), str(receipt.revision_id)), AllFields(), Unordered()),
    )
    if revision is None or revision.source_sha256 != receipt.source_sha256:
        raise PinnedPortableSourceUnavailable()
    if sha256(revision.source.encode("utf-8")).hexdigest() != receipt.source_sha256:
        raise PinnedPortableSourceUnavailable()
    return PinnedPortableSource(revision.source, revision.source_sha256)


class DatabasePinnedPortableSourceReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read_pinned_source(self, connector_id: UUID) -> PinnedPortableSource:
        try:
            async with self._database.read_session() as session:
                managed = await read_managed_connector(session, connector_id)
                _, source = await read_effective_pin(session, managed)
                return source
        except (ManagedConnectorNotFound, PinnedPortableSourceUnavailable):
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def read_pinned_bundle(self, connector_id: UUID) -> PinnedPortableBundle:
        try:
            async with self._database.read_session() as session:
                managed = await read_managed_connector(session, connector_id)
                pin, source = await read_effective_pin(session, managed)
                catalog = await session.find_one(
                    MANAGED_TOOL_CATALOG_TABLE,
                    Query(Equals(MANAGED_TOOL_CATALOG_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
                )
                if catalog is None or not isinstance(catalog.tool_keys.root, ManagedToolDescriptions):
                    raise PinnedPortableSourceUnavailable()
                return PinnedPortableBundle(pin, source, ManagedToolInventoryAvailable(tuple(catalog.tool_keys.root.tools)))
        except (ManagedConnectorNotFound, PinnedPortableSourceUnavailable):
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None
