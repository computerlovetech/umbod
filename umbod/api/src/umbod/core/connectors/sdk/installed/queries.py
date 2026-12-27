from collections import Counter
from itertools import batched
from re import fullmatch
from uuid import UUID

from umbod.core.persistence import (
    AllFields, AnyOf, Equals, OneOf, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, Query, ReadSession, Unordered,
)

from ..drafts import DraftReadUnavailable, DraftReceipt, DraftRevision, DraftRevisionNotFound
from ..drafts.queries import require_draft_read
from ..drafts.schema import DRAFT_ID, DRAFT_TABLE, SHARED_DRAFT_ID, SHARED_DRAFT_TABLE
from ..drafts.store import find_revision_bytes
from .models import InstalledKey, InstalledOrigin, InstalledOriginUnavailable, McpOrigin, NoCandidate, SourceOrigin
from .schema import CONNECTOR_ID as INSTALLED_CONNECTOR_ID
from .schema import DRAFT_ID as INSTALLED_DRAFT_ID
from .schema import INSTALLATIONS, SYSTEM_ISSUER, SYSTEM_SUBJECT, InstallationRow

_READ_ERRORS = (PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError, ValueError)


def _uuid(value: str) -> UUID:
    try:
        parsed = UUID(value)
    except ValueError:
        raise InstalledOriginUnavailable() from None
    if str(parsed) != value:
        raise InstalledOriginUnavailable()
    return parsed


def decode_origin(row: InstallationRow) -> InstalledOrigin:
    draft_id = _uuid(row.draft_id)
    candidate: DraftReceipt | NoCandidate = NoCandidate.NONE
    if row.status == "pending":
        if not row.selected or not fullmatch("[0-9a-f]{64}", row.candidate_sha256):
            raise InstalledOriginUnavailable()
        candidate = DraftReceipt(draft_id, _uuid(row.candidate_id), row.candidate_sha256)
    elif row.status not in ("failed", "current") or row.candidate_id or row.candidate_sha256:
        raise InstalledOriginUnavailable()
    return InstalledOrigin(
        InstalledKey(row.name, row.directory), draft_id, _uuid(row.connector_id), row.generation, row.selected, row.status, candidate,
    )


async def _ownership(session: ReadSession, ids: tuple[str, ...]) -> dict[str, str]:
    from ..managed.schema import CONNECTOR_ID, DRAFT_ID, MANAGED_CONNECTOR_TABLE, MANAGED_PIN_PROJECTION

    managed = await session.find_many(
        MANAGED_CONNECTOR_TABLE, Query(OneOf(DRAFT_ID, ids), MANAGED_PIN_PROJECTION, Unordered()),
    )
    if not managed:
        return {}
    pins = await session.find_many(
        MANAGED_CONNECTOR_TABLE, Query(OneOf(CONNECTOR_ID, tuple(pin.connector_id for pin in managed)), MANAGED_PIN_PROJECTION, Unordered()),
    )
    return {pin.draft_id: pin.connector_id for pin in pins}


async def _batch_origins(session: ReadSession, ids: tuple[str, ...], owners: dict[str, str]) -> dict[str, SourceOrigin]:
    markers = await session.find_many(SHARED_DRAFT_TABLE, Query(OneOf(SHARED_DRAFT_ID, ids), AllFields(), Unordered()))
    drafts = await session.find_many(DRAFT_TABLE, Query(OneOf(DRAFT_ID, ids), AllFields(), Unordered()))
    connectors = tuple(owners[key] for key in ids if key in owners)
    by_draft = OneOf(INSTALLED_DRAFT_ID, ids)
    predicate = AnyOf((by_draft, OneOf(INSTALLED_CONNECTOR_ID, connectors))) if connectors else by_draft
    rows = await session.find_many(INSTALLATIONS, Query(predicate, AllFields(), Unordered()))
    shared = {marker.draft_id for marker in markers}
    counts = Counter(row.draft_id for row in rows)
    claims = Counter(row.connector_id for row in rows)
    origins: dict[str, SourceOrigin] = {}
    system: set[str] = set()
    for draft in drafts:
        key = draft.draft_id
        if key in shared:
            if draft.issuer != SYSTEM_ISSUER and key not in counts and owners.get(key) not in claims:
                origins[key] = McpOrigin.MCP
        elif (draft.issuer, draft.subject) == (SYSTEM_ISSUER, SYSTEM_SUBJECT):
            system.add(key)
    for row in rows:
        if row.draft_id not in system or counts[row.draft_id] != 1 or claims[row.connector_id] != 1:
            continue
        if owners.get(row.draft_id) == row.connector_id:
            origins[row.draft_id] = decode_origin(row)
    return origins


async def managed_origins(session: ReadSession, draft_ids: tuple[str, ...]) -> dict[str, SourceOrigin]:
    owners: dict[str, str] = {}
    for ids in batched(draft_ids, 200):
        owners.update(await _ownership(session, ids))
    return await _eligible_origins(session, draft_ids, owners)


async def catalog_origins(session: ReadSession, owners: dict[str, str]) -> dict[str, SourceOrigin]:
    return await _eligible_origins(session, tuple(owners), owners)


async def _eligible_origins(session: ReadSession, draft_ids: tuple[str, ...], owners: dict[str, str]) -> dict[str, SourceOrigin]:
    counts = Counter(owners.values())
    distinct = (key for key in draft_ids if key not in owners or counts[owners[key]] == 1)
    eligible: dict[str, SourceOrigin] = {}
    for ids in batched(distinct, 200):
        try:
            origins = await _batch_origins(session, ids, owners)
        except InstalledOriginUnavailable as error:
            raise PersistenceDecodingError(INSTALLATIONS.name, "ownership", error) from None
        eligible.update({key: value for key, value in origins.items() if value is McpOrigin.MCP or value.selected})
    return eligible


async def managed_draft_ids(session: ReadSession, draft_ids: tuple[str, ...]) -> frozenset[str]:
    return frozenset(await managed_origins(session, draft_ids))


async def installed_origin(session: ReadSession, draft_id: UUID) -> SourceOrigin:
    try:
        ids = (str(draft_id),)
        owners = await _ownership(session, ids)
        if len(owners) > 1:
            raise InstalledOriginUnavailable()
        origins = await _batch_origins(session, ids, owners)
        if str(draft_id) in origins:
            return origins[str(draft_id)]
    except _READ_ERRORS:
        raise InstalledOriginUnavailable() from None
    raise InstalledOriginUnavailable()


async def connector_origin(session: ReadSession, connector_id: UUID) -> SourceOrigin:
    from ..managed.schema import CONNECTOR_ID, MANAGED_CONNECTOR_TABLE, MANAGED_PIN_PROJECTION

    try:
        matches = await session.find_many(
            MANAGED_CONNECTOR_TABLE, Query(Equals(CONNECTOR_ID, str(connector_id)), MANAGED_PIN_PROJECTION, Unordered(), 2),
        )
        if len(matches) != 1:
            raise InstalledOriginUnavailable()
        key = str(_uuid(matches[0].draft_id))
        origins = await _batch_origins(session, (key,), {key: str(connector_id)})
        if key not in origins:
            raise InstalledOriginUnavailable()
        return origins[key]
    except _READ_ERRORS:
        raise InstalledOriginUnavailable() from None


async def installed_pin(session: ReadSession, origin: InstalledOrigin) -> DraftReceipt:
    from ..managed.schema import ACTIVE_REVISION_CONNECTOR_ID, MANAGED_ACTIVE_REVISION_TABLE

    pin = await session.find_one(
        MANAGED_ACTIVE_REVISION_TABLE,
        Query(Equals(ACTIVE_REVISION_CONNECTOR_ID, str(origin.connector_id)), AllFields(), Unordered()),
    )
    if pin is None or pin.connector_id != str(origin.connector_id):
        raise InstalledOriginUnavailable()
    return DraftReceipt(origin.draft_id, _uuid(pin.revision_id), pin.source_sha256)


async def read_installed_revision(session: ReadSession, draft_id: UUID, revision_id: UUID) -> DraftRevision:
    try:
        origin = await installed_origin(session, draft_id)
        if not isinstance(origin, InstalledOrigin) or not origin.selected:
            raise DraftRevisionNotFound()
        expected = origin.candidate
        if not isinstance(expected, DraftReceipt) or expected.revision_id != revision_id:
            expected = await installed_pin(session, origin)
        if expected.revision_id != revision_id:
            raise DraftRevisionNotFound()
        revision = require_draft_read(await find_revision_bytes(session, draft_id, revision_id))
        if revision.receipt != expected:
            raise DraftReadUnavailable()
        return revision
    except (*_READ_ERRORS, InstalledOriginUnavailable):
        raise DraftReadUnavailable() from None
