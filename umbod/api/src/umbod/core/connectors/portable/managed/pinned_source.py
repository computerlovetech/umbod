from dataclasses import dataclass, field
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from umbod.core.identity.portable import managed_id_from_permission_id
from umbod.core.persistence import AllFields, AllOf, Database, Equals, Query, ReadSession, Unordered

from ..drafts import DraftReceipt
from ..drafts.queries import revision_filter, shared_draft_ids
from ..drafts.schema import REVISION_DIGEST, REVISION_TABLE
from .catalog_models import ManagedToolInventoryAvailable
from .evidence import read_authored_description, read_tool_inventory
from .models import ManagedHttpTargetDeclaration
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .schema import (
    ACTIVE_REVISION_CONNECTOR_ID,
    CONNECTOR_ID,
    HTTP_TARGET_CONNECTOR_ID,
    HTTP_TARGET_REVISION_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    MANAGED_HTTP_TARGET_TABLE,
    ManagedActiveRevision,
    ManagedConnectorRow,
    ManagedPinRow,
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
    http_targets: tuple[ManagedHttpTargetDeclaration, ...]


@dataclass(frozen=True, slots=True)
class PinnedPortableHttpTargets:
    pin: EffectivePortablePin
    targets: tuple[ManagedHttpTargetDeclaration, ...]


class PinnedPortableHttpTargetReader(Protocol):
    async def read_pinned_http_targets(self, connector_id: UUID) -> PinnedPortableHttpTargets: ...


class PinnedPortableSourceUnavailable(Exception):
    pass


class PinnedPortableBundleReader(PinnedPortableHttpTargetReader, Protocol):
    async def read_pinned_bundle(self, connector_id: UUID) -> PinnedPortableBundle: ...


async def read_managed_connector(session: ReadSession, connector_id: UUID) -> ManagedConnectorRow:
    managed = await session.find_one(
        MANAGED_CONNECTOR_TABLE, Query(Equals(CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
    )
    if managed is None:
        raise ManagedConnectorNotFound()
    return managed


async def require_managed_permission_target(session: ReadSession, permission_id: str) -> None:
    try:
        connector_id = managed_id_from_permission_id(permission_id)
    except ValueError:
        return
    await read_managed_connector(session, connector_id)


def effective_pin(draft_id: str, pin: ManagedPinRow | ManagedActiveRevision) -> EffectivePortablePin:
    return EffectivePortablePin(DraftReceipt(UUID(draft_id), UUID(pin.revision_id), pin.source_sha256), pin.profile_id)


async def _read_effective_pin(session: ReadSession, managed: ManagedConnectorRow) -> EffectivePortablePin:
    if not await shared_draft_ids(session, (managed.draft_id,)):
        raise PinnedPortableSourceUnavailable()
    active = await session.find_one(
        MANAGED_ACTIVE_REVISION_TABLE,
        Query(Equals(ACTIVE_REVISION_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    return effective_pin(managed.draft_id, managed if active is None else active)


async def read_effective_pin_metadata(session: ReadSession, managed: ManagedConnectorRow) -> EffectivePortablePin:
    pin = await _read_effective_pin(session, managed)
    receipt = pin.revision
    digest = await session.find_one(
        REVISION_TABLE, Query(revision_filter(str(receipt.draft_id), str(receipt.revision_id)), REVISION_DIGEST, Unordered()),
    )
    if digest is None or digest.source_sha256 != receipt.source_sha256:
        raise PinnedPortableSourceUnavailable()
    return pin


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


async def _read_http_targets(
    session: ReadSession, connector_id: UUID, pin: EffectivePortablePin,
) -> tuple[ManagedHttpTargetDeclaration, ...]:
    rows = await session.find_many(
        MANAGED_HTTP_TARGET_TABLE,
        Query(AllOf((
            Equals(HTTP_TARGET_CONNECTOR_ID, str(connector_id)),
            Equals(HTTP_TARGET_REVISION_ID, str(pin.revision.revision_id)),
        )), AllFields(), Unordered()),
    )
    return tuple(
        ManagedHttpTargetDeclaration(target_id=row.target_id, description=row.description)
        for row in sorted(rows, key=lambda row: row.target_id)
    )


class DatabasePinnedPortableSourceReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read_pinned_http_targets(self, connector_id: UUID) -> PinnedPortableHttpTargets:
        try:
            async with self._database.read_session() as session:
                managed = await read_managed_connector(session, connector_id)
                pin = await read_effective_pin_metadata(session, managed)
                return PinnedPortableHttpTargets(pin, await _read_http_targets(session, connector_id, pin))
        except (ManagedConnectorNotFound, PinnedPortableSourceUnavailable):
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def read_pinned_source(self, connector_id: UUID) -> PinnedPortableSource:
        try:
            async with self._database.read_session() as session:
                managed = await read_managed_connector(session, connector_id)
                pin = await _read_effective_pin(session, managed)
                return await read_pinned_revision(session, pin.revision)
        except (ManagedConnectorNotFound, PinnedPortableSourceUnavailable):
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None

    async def read_pinned_bundle(self, connector_id: UUID) -> PinnedPortableBundle:
        try:
            async with self._database.read_session() as session:
                managed = await read_managed_connector(session, connector_id)
                pin = await _read_effective_pin(session, managed)
                inventory = await read_tool_inventory(session, managed.connector_id)
                if not isinstance(inventory, ManagedToolInventoryAvailable):
                    raise PinnedPortableSourceUnavailable()
                if await read_authored_description(session, managed.connector_id) is None:
                    raise PinnedPortableSourceUnavailable()
                source = await read_pinned_revision(session, pin.revision)
                return PinnedPortableBundle(pin, source, inventory, await _read_http_targets(session, connector_id, pin))
        except (ManagedConnectorNotFound, PinnedPortableSourceUnavailable):
            raise
        except Exception:
            raise ManagedCatalogUnavailable() from None
