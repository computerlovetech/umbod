from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum, auto
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from pydantic import ValidationError

from umbod.core.identity.portable import managed_id_from_permission_id
from umbod.core.persistence import (
    AllFields,
    AllOf,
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


class _MissingConnectorRow(Enum):
    NOT_FOUND = auto()


class _UnavailablePinnedEvidence(Enum):
    UNAVAILABLE = auto()


type PinnedRead[T] = T | _MissingConnectorRow | _UnavailablePinnedEvidence


def require_pinned_read[T](result: PinnedRead[T]) -> T:
    if isinstance(result, _MissingConnectorRow):
        raise ManagedConnectorNotFound()
    if isinstance(result, _UnavailablePinnedEvidence):
        raise PinnedPortableSourceUnavailable()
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
    await read_managed_connector(session, connector_id)


class _InvalidPinIdentity(PersistenceDecodingError):
    pass


def effective_pin(draft_id: str, pin: ManagedPinRow | ManagedActiveRevision) -> EffectivePortablePin:
    return EffectivePortablePin(DraftReceipt(UUID(draft_id), UUID(pin.revision_id), pin.source_sha256), pin.profile_id)


async def _find_effective_pin(
    session: ReadSession, managed: ManagedConnectorRow,
) -> EffectivePortablePin | _UnavailablePinnedEvidence:
    if not await shared_draft_ids(session, (managed.draft_id,)):
        return _UnavailablePinnedEvidence.UNAVAILABLE
    active = await session.find_one(
        MANAGED_ACTIVE_REVISION_TABLE,
        Query(Equals(ACTIVE_REVISION_CONNECTOR_ID, managed.connector_id), AllFields(), Unordered()),
    )
    try:
        return effective_pin(managed.draft_id, managed if active is None else active)
    except ValueError:
        table = MANAGED_CONNECTOR_TABLE if active is None else MANAGED_ACTIVE_REVISION_TABLE
        failure = _InvalidPinIdentity(table.name, "pin", ValueError("Invalid stored pin identity"))
    raise failure from None


async def find_effective_pin_metadata(
    session: ReadSession, managed: ManagedConnectorRow,
) -> EffectivePortablePin | _UnavailablePinnedEvidence:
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


async def read_effective_pin_metadata(session: ReadSession, managed: ManagedConnectorRow) -> EffectivePortablePin:
    return require_pinned_read(await find_effective_pin_metadata(session, managed))


async def find_pinned_revision(
    session: ReadSession, receipt: DraftReceipt,
) -> PinnedPortableSource | _UnavailablePinnedEvidence:
    revision = await session.find_one(
        REVISION_TABLE,
        Query(revision_filter(str(receipt.draft_id), str(receipt.revision_id)), AllFields(), Unordered()),
    )
    if revision is None or revision.source_sha256 != receipt.source_sha256:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    if sha256(revision.source.encode("utf-8")).hexdigest() != receipt.source_sha256:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    return PinnedPortableSource(revision.source, revision.source_sha256)


async def read_pinned_revision(session: ReadSession, receipt: DraftReceipt) -> PinnedPortableSource:
    return require_pinned_read(await find_pinned_revision(session, receipt))


async def read_http_targets(
    session: ReadSession, connector_id: UUID, pin: EffectivePortablePin, inventory: ManagedToolInventoryAvailable,
) -> tuple[ManagedHttpTargetDeclaration, ...]:
    rows = await session.find_many(
        MANAGED_HTTP_TARGET_TABLE,
        Query(AllOf((
            Equals(HTTP_TARGET_CONNECTOR_ID, str(connector_id)),
            Equals(HTTP_TARGET_REVISION_ID, str(pin.revision.revision_id)),
        )), AllFields(), Unordered()),
    )
    if (inventory.http_requirements.keys() | inventory.token_headers.keys()) - {row.target_id for row in rows}:
        raise PersistenceDecodingError(MANAGED_HTTP_TARGET_TABLE.name, "target", ValueError("Missing stored HTTP target"))
    try:
        return tuple(
            inventory.http_target(row.target_id, row.description)
            for row in sorted(rows, key=lambda row: row.target_id)
        )
    except ValidationError:
        failure = PersistenceDecodingError(MANAGED_HTTP_TARGET_TABLE.name, "target", ValueError("Invalid stored HTTP target"))
    raise failure from None


async def _find_connector_pin(
    session: ReadSession, connector_id: UUID,
) -> PinnedRead[tuple[ManagedConnectorRow, EffectivePortablePin]]:
    managed = await find_managed_connector(session, connector_id)
    if isinstance(managed, _MissingConnectorRow):
        return managed
    pin = await _find_effective_pin(session, managed)
    if isinstance(pin, _UnavailablePinnedEvidence):
        return pin
    return managed, pin


async def find_pinned_http_targets(session: ReadSession, connector_id: UUID) -> PinnedRead[PinnedPortableHttpTargets]:
    managed = await find_managed_connector(session, connector_id)
    if isinstance(managed, _MissingConnectorRow):
        return managed
    pin = await find_effective_pin_metadata(session, managed)
    if isinstance(pin, _UnavailablePinnedEvidence):
        return pin
    inventory = await read_tool_inventory(session, managed.connector_id)
    available = isinstance(inventory, ManagedToolInventoryAvailable)
    targets = await read_http_targets(session, connector_id, pin, inventory if available else ManagedToolInventoryAvailable(()))
    if targets and not available:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    return PinnedPortableHttpTargets(pin, targets)


async def _find_pinned_source(session: ReadSession, connector_id: UUID) -> PinnedRead[PinnedPortableSource]:
    result = await _find_connector_pin(session, connector_id)
    if isinstance(result, (_MissingConnectorRow, _UnavailablePinnedEvidence)):
        return result
    _, pin = result
    return await find_pinned_revision(session, pin.revision)


async def _find_pinned_bundle(session: ReadSession, connector_id: UUID) -> PinnedRead[PinnedPortableBundle]:
    result = await _find_connector_pin(session, connector_id)
    if isinstance(result, (_MissingConnectorRow, _UnavailablePinnedEvidence)):
        return result
    managed, pin = result
    inventory = await read_tool_inventory(session, managed.connector_id)
    if not isinstance(inventory, ManagedToolInventoryAvailable):
        return _UnavailablePinnedEvidence.UNAVAILABLE
    if await read_authored_description(session, managed.connector_id) is None:
        return _UnavailablePinnedEvidence.UNAVAILABLE
    source = await find_pinned_revision(session, pin.revision)
    if isinstance(source, _UnavailablePinnedEvidence):
        return source
    targets = await read_http_targets(session, connector_id, pin, inventory)
    return PinnedPortableBundle(pin, source, inventory, targets)


class DatabasePinnedPortableSourceReader:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def read_pinned_http_targets(self, connector_id: UUID) -> PinnedPortableHttpTargets:
        return await self._read_pinned(connector_id, find_pinned_http_targets)

    async def read_pinned_source(self, connector_id: UUID) -> PinnedPortableSource:
        return await self._read_pinned(connector_id, _find_pinned_source)

    async def read_pinned_bundle(self, connector_id: UUID) -> PinnedPortableBundle:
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
            UnicodeEncodeError,
            ValidationError,
        ):
            failure = ManagedCatalogUnavailable()
        else:
            return require_pinned_read(result)
        raise failure from None
