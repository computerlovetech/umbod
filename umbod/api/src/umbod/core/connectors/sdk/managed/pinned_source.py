from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Protocol
from uuid import UUID

from pydantic import ValidationError

from umbod.core.capabilities.descriptions import CapabilityDescription
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.persistence import (
    AllFields,
    Database,
    Equals,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    Query,
    ReadSession,
    Unordered,
)

from ..drafts import DraftReceipt
from ..source import ConnectorSource, InvalidConnectorSource, decode_source
from ..drafts.queries import revision_filter
from ..installed.models import McpOrigin
from ..installed.queries import managed_draft_ids, managed_origins
from ..drafts.schema import REVISION_DIGEST, REVISION_TABLE
from .revision_inspection import valid_delivery
from .catalog_models import ManagedInventoryAvailable
from .evidence import InventoryRecord, read_authored_description, read_inventory_record, snapshot_digest
from .models import InactiveConnectorSnapshot
from .inventory_store import read_target_inventory
from .target_inventory import TargetInventory
from .ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from .schema import (
    ACTIVE_REVISION_CONNECTOR_ID,
    CONNECTOR_ID,
    MANAGED_ACTIVE_REVISION_TABLE,
    MANAGED_CONNECTOR_TABLE,
    ManagedActiveRevision,
    ManagedConnectorRow,
    ManagedPinRow,
)


@dataclass(frozen=True, slots=True)
class PinnedSdkSource:
    source: ConnectorSource = field(repr=False)
    source_sha256: str


@dataclass(frozen=True, slots=True)
class EffectiveSdkPin:
    revision: DraftReceipt
    profile_id: str


@dataclass(frozen=True, slots=True)
class PinnedSdkBundle:
    pin: EffectiveSdkPin
    source: PinnedSdkSource
    inventory: ManagedInventoryAvailable
    targets: TargetInventory
    snapshot_sha256: str


@dataclass(frozen=True, slots=True)
class PinnedTargets:
    pin: EffectiveSdkPin
    targets: TargetInventory


class PinnedTargetReader(Protocol):
    async def read_pinned_targets(self, connector_id: UUID) -> PinnedTargets: ...


class PinnedSdkSourceUnavailable(Exception):
    pass


class PinnedSdkBundleReader(PinnedTargetReader, Protocol):
    async def read_pinned_bundle(self, connector_id: UUID) -> PinnedSdkBundle: ...


class _MissingConnectorRow(Enum):
    NOT_FOUND = auto()


class _UnavailablePinnedEvidence(Enum):
    UNAVAILABLE = auto()


type PinnedRead[T] = T | _MissingConnectorRow | _UnavailablePinnedEvidence


def require_pinned_read[T](result: PinnedRead[T]) -> T:
    if isinstance(result, _MissingConnectorRow):
        raise ManagedConnectorNotFound()
    if isinstance(result, _UnavailablePinnedEvidence):
        raise PinnedSdkSourceUnavailable()
    return result


async def find_managed_connector(session: ReadSession, connector_id: UUID) -> ManagedConnectorRow | _MissingConnectorRow:
    managed = await session.find_one(
        MANAGED_CONNECTOR_TABLE, Query(Equals(CONNECTOR_ID, str(connector_id)), AllFields(), Unordered()),
    )
    return _MissingConnectorRow.NOT_FOUND if managed is None else managed


async def read_managed_connector(session: ReadSession, connector_id: UUID) -> ManagedConnectorRow:
    return require_pinned_read(await find_managed_connector(session, connector_id))


async def require_managed_permission_target(session: ReadSession, permission_id: str) -> None:
    try:
        connector_id = managed_id_from_permission_id(permission_id)
    except ValueError:
        return
    managed = await read_managed_connector(session, connector_id)
    if not await managed_draft_ids(session, (managed.draft_id,)):
        raise ManagedConnectorNotFound()


class _InvalidPinIdentity(PersistenceDecodingError):
    pass


def effective_pin(draft_id: str, pin: ManagedPinRow | ManagedActiveRevision) -> EffectiveSdkPin:
    return EffectiveSdkPin(DraftReceipt(UUID(draft_id), UUID(pin.revision_id), pin.source_sha256), pin.profile_id)


async def _find_effective_pin(
    session: ReadSession, managed: ManagedConnectorRow,
) -> EffectiveSdkPin | _UnavailablePinnedEvidence:
    origins = await managed_origins(session, (managed.draft_id,))
    if managed.draft_id not in origins:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    active = await session.find_one(
        MANAGED_ACTIVE_REVISION_TABLE,
        Query(Equals(ACTIVE_REVISION_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    if active is None and origins[managed.draft_id] is not McpOrigin.MCP:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    try:
        stored = managed if active is None else active
        pin = effective_pin(managed.draft_id, stored)
        if origins[managed.draft_id] is not McpOrigin.MCP and not await valid_delivery(session, pin.revision, pin.profile_id):
            return _UnavailablePinnedEvidence.UNAVAILABLE
        if str(pin.revision.revision_id) != stored.revision_id:
            return _UnavailablePinnedEvidence.UNAVAILABLE
        return pin
    except ValueError:
        table = MANAGED_CONNECTOR_TABLE if active is None else MANAGED_ACTIVE_REVISION_TABLE
        failure = _InvalidPinIdentity(table.name, "pin", ValueError("Invalid stored pin identity"))
    raise failure from None


async def find_effective_pin_metadata(
    session: ReadSession, managed: ManagedConnectorRow,
) -> EffectiveSdkPin | _UnavailablePinnedEvidence:
    pin = await _find_effective_pin(session, managed)
    if isinstance(pin, _UnavailablePinnedEvidence):
        return pin
    receipt = pin.revision
    digest = await session.find_one(
        REVISION_TABLE, Query(revision_filter(str(receipt.draft_id), str(receipt.revision_id)), REVISION_DIGEST, Unordered()),
    )
    if digest is None or digest.source_sha256 != receipt.source_sha256:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    return pin


async def read_effective_pin_metadata(session: ReadSession, managed: ManagedConnectorRow) -> EffectiveSdkPin:
    return require_pinned_read(await find_effective_pin_metadata(session, managed))


async def find_pinned_revision(
    session: ReadSession, receipt: DraftReceipt,
) -> PinnedSdkSource | _UnavailablePinnedEvidence:
    revision = await session.find_one(
        REVISION_TABLE,
        Query(revision_filter(str(receipt.draft_id), str(receipt.revision_id)), AllFields(), Unordered()),
    )
    if revision is None or revision.source_sha256 != receipt.source_sha256:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    try:
        source = decode_source(revision.source, receipt.source_sha256)
    except InvalidConnectorSource:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    return PinnedSdkSource(source, revision.source_sha256)


async def pinned_revision_available(session: ReadSession, receipt: DraftReceipt) -> bool:
    return isinstance(await find_pinned_revision(session, receipt), PinnedSdkSource)


async def find_verified_pin(
    session: ReadSession, managed: ManagedConnectorRow,
) -> EffectiveSdkPin | _UnavailablePinnedEvidence:
    pin = await _find_effective_pin(session, managed)
    if isinstance(pin, EffectiveSdkPin) and await pinned_revision_available(session, pin.revision):
        return pin
    return _UnavailablePinnedEvidence.UNAVAILABLE


async def read_pinned_revision(session: ReadSession, receipt: DraftReceipt) -> PinnedSdkSource:
    return require_pinned_read(await find_pinned_revision(session, receipt))


async def find_pinned_targets(session: ReadSession, connector_id: UUID) -> PinnedRead[PinnedTargets]:
    managed = await find_managed_connector(session, connector_id)
    if isinstance(managed, _MissingConnectorRow):
        return managed
    pin = await find_effective_pin_metadata(session, managed)
    if isinstance(pin, _UnavailablePinnedEvidence):
        return pin
    evidence = await _verified_catalog(session, managed, pin)
    if isinstance(evidence, _UnavailablePinnedEvidence):
        return evidence
    return PinnedTargets(pin, evidence.snapshot.targets)


@dataclass(frozen=True, slots=True)
class _VerifiedCatalog:
    snapshot: InactiveConnectorSnapshot
    inventory: ManagedInventoryAvailable
    digest: str


async def _verified_catalog(
    session: ReadSession, managed: ManagedConnectorRow, pin: EffectiveSdkPin,
) -> _VerifiedCatalog | _UnavailablePinnedEvidence:
    record = await read_inventory_record(session, managed.connector_id)
    if not isinstance(record, InventoryRecord) or not pin.profile_id.strip() or managed.status != "inactive":
        return _UnavailablePinnedEvidence.UNAVAILABLE
    description = await read_authored_description(session, managed.connector_id)
    if description is None:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    inventory = record.inventory()
    targets = await read_target_inventory(session, UUID(managed.connector_id), pin.revision.revision_id, inventory)
    snapshot = catalog_snapshot(managed, record, description, targets)
    if snapshot_digest(snapshot, pin) != record.snapshot_sha256:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    return _VerifiedCatalog(snapshot, inventory, record.snapshot_sha256)


def catalog_snapshot(
    managed: ManagedConnectorRow, record: InventoryRecord, description: CapabilityDescription, targets: TargetInventory,
) -> InactiveConnectorSnapshot:
    return InactiveConnectorSnapshot(
        managed.declared_connector_id, managed.display_name, managed.description,
        managed.configuration_schema_json, record.capabilities, description, targets,
    )


async def find_pinned_manifest(
    session: ReadSession, managed: ManagedConnectorRow,
) -> PinnedRead[tuple[PinnedSdkBundle, CapabilityDescription]]:
    pin = await _find_effective_pin(session, managed)
    if isinstance(pin, _UnavailablePinnedEvidence):
        return pin
    catalog = await _verified_catalog(session, managed, pin)
    if isinstance(catalog, _UnavailablePinnedEvidence):
        return catalog
    source = await find_pinned_revision(session, pin.revision)
    if isinstance(source, _UnavailablePinnedEvidence):
        return source
    bundle = PinnedSdkBundle(pin, source, catalog.inventory, catalog.snapshot.targets, catalog.digest)
    return bundle, catalog.snapshot.capability_description


async def _find_pinned_bundle(session: ReadSession, connector_id: UUID) -> PinnedRead[PinnedSdkBundle]:
    managed = await find_managed_connector(session, connector_id)
    if isinstance(managed, _MissingConnectorRow):
        return managed
    result = await find_pinned_manifest(session, managed)
    return result[0] if isinstance(result, tuple) else result


class DatabasePinnedSdkSourceReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read_pinned_targets(self, connector_id: UUID) -> PinnedTargets:
        return await self._read_pinned(connector_id, find_pinned_targets)

    async def read_pinned_bundle(self, connector_id: UUID) -> PinnedSdkBundle:
        return await self._read_pinned(connector_id, _find_pinned_bundle)

    async def _read_pinned[T](
        self, connector_id: UUID, find: Callable[[ReadSession, UUID], Awaitable[PinnedRead[T]]],
    ) -> T:
        try:
            async with self._database.read_session() as session:
                result = await find(session, connector_id)
        except (
            PersistenceBusyError,
            PersistenceDecodingError,
            PersistenceOperationError,
            ValidationError,
        ):
            failure = ManagedCatalogUnavailable()
        else:
            return require_pinned_read(result)
        raise failure from None
