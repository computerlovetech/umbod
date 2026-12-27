from enum import Enum, auto
from re import fullmatch
from uuid import UUID

from umbod.core.persistence import AllFields, AllOf, Equals, GreaterThan, NoFilter, OneOf, OrderBy, Predicate, Query, ReadSession, Unordered

from ..installed.schema import DRAFT_ID as INSTALLED_DRAFT_ID
from ..installed.schema import INSTALLATIONS, SYSTEM_ISSUER
from .errors import DraftReadUnavailable, DraftRevisionNotFound
from .models import DraftAuthor, DraftMetadata, DraftValidationSummary, NoDraftValidation, StartOfDraftList
from .schema import (
    ACTOR_DRAFT_ID,
    ACTOR_REVISION_ID,
    DRAFT_ID,
    DRAFT_TABLE,
    REVISION_ACTOR_TABLE,
    REVISION_DRAFT_ID,
    REVISION_ID,
    REVISION_VALIDATION_TABLE,
    SHARED_DRAFT_ID,
    SHARED_DRAFT_TABLE,
    VALIDATION_DRAFT_ID,
    VALIDATION_REVISION_ID,
    DraftKey,
    DraftRow,
    RevisionActorRow,
    RevisionRow,
)


class DraftReadFailure(Enum):
    NOT_FOUND = auto()
    UNAVAILABLE = auto()


def require_draft_read[T](result: T | DraftReadFailure) -> T:
    if result is DraftReadFailure.NOT_FOUND:
        raise DraftRevisionNotFound("Draft or revision not found")
    if result is DraftReadFailure.UNAVAILABLE:
        raise DraftReadUnavailable("Could not read the draft revision")
    return result


async def shared_draft(session: ReadSession, draft_id: UUID) -> DraftRow:
    return require_draft_read(await find_shared_draft(session, draft_id))


async def find_shared_draft(session: ReadSession, draft_id: UUID) -> DraftRow | DraftReadFailure:
    marker = await session.find_one(
        SHARED_DRAFT_TABLE, Query(Equals(SHARED_DRAFT_ID, str(draft_id)), AllFields(), Unordered())
    )
    if marker is None or await installed_markers(session, (marker.draft_id,)):
        return DraftReadFailure.NOT_FOUND
    draft = await session.find_one(DRAFT_TABLE, Query(Equals(DRAFT_ID, marker.draft_id), AllFields(), Unordered()))
    return DraftReadFailure.UNAVAILABLE if draft is None or draft.issuer == SYSTEM_ISSUER else draft


async def installed_markers(session: ReadSession, draft_ids: tuple[str, ...]) -> frozenset[str]:
    rows = await session.find_many(
        INSTALLATIONS, Query(OneOf(INSTALLED_DRAFT_ID, draft_ids), AllFields(), Unordered()),
    )
    return frozenset(row.draft_id for row in rows)


async def shared_draft_ids(session: ReadSession, draft_ids: tuple[str, ...]) -> frozenset[str]:
    confirmed: set[str] = set()
    for start in range(0, len(draft_ids), 200):
        batch = draft_ids[start : start + 200]
        markers = await session.find_many(
            SHARED_DRAFT_TABLE, Query(OneOf(SHARED_DRAFT_ID, batch), AllFields(), Unordered()),
        )
        if markers:
            drafts = await session.find_many(
                DRAFT_TABLE, Query(OneOf(DRAFT_ID, tuple(marker.draft_id for marker in markers)), AllFields(), Unordered()),
            )
            installed = await installed_markers(session, batch)
            confirmed.update(
                draft.draft_id for draft in drafts if draft.draft_id not in installed and draft.issuer != SYSTEM_ISSUER
            )
    return frozenset(confirmed)


async def find_shared_drafts(
    session: ReadSession, limit: int, cursor: UUID | StartOfDraftList,
) -> tuple[DraftRow, ...] | DraftReadFailure:
    markers = await session.find_many(
        SHARED_DRAFT_TABLE,
        Query(_shared_cursor(cursor), AllFields(), OrderBy((SHARED_DRAFT_ID,)), limit),
    )
    if not markers:
        return ()
    ids = tuple(marker.draft_id for marker in markers)
    rows = await session.find_many(DRAFT_TABLE, Query(OneOf(DRAFT_ID, ids), AllFields(), Unordered()))
    by_id = {draft.draft_id: draft for draft in rows if draft.issuer != SYSTEM_ISSUER}
    if await installed_markers(session, ids) or any(draft_id not in by_id for draft_id in ids):
        return DraftReadFailure.UNAVAILABLE
    return tuple(by_id[draft_id] for draft_id in ids)


def _shared_cursor(cursor: UUID | StartOfDraftList) -> Predicate[DraftKey]:
    return GreaterThan(SHARED_DRAFT_ID, str(cursor)) if isinstance(cursor, UUID) else NoFilter()


def revision_filter(draft_id: str, revision_id: str) -> Predicate[RevisionRow]:
    return AllOf((Equals(REVISION_DRAFT_ID, draft_id), Equals(REVISION_ID, revision_id)))


async def find_draft_metadata(session: ReadSession, draft: DraftRow, source_sha256: str) -> DraftMetadata | DraftReadFailure:
    actor = await session.find_one(
        REVISION_ACTOR_TABLE,
        Query(
            AllOf((Equals(ACTOR_DRAFT_ID, draft.draft_id), Equals(ACTOR_REVISION_ID, draft.head_revision_id))),
            AllFields(),
            Unordered(),
        ),
    )
    if actor is None:
        return DraftReadFailure.UNAVAILABLE
    validation = await session.find_one(
        REVISION_VALIDATION_TABLE,
        Query(
            AllOf((Equals(VALIDATION_DRAFT_ID, draft.draft_id), Equals(VALIDATION_REVISION_ID, draft.head_revision_id))),
            AllFields(),
            Unordered(),
        ),
    )
    summary = (
        DraftValidationSummary(validation.status, validation.profile_id) if validation is not None else NoDraftValidation()
    )
    return _decode_draft_metadata(draft, actor, source_sha256, summary)


def _decode_draft_metadata(
    draft: DraftRow, actor: RevisionActorRow, source_sha256: str, validation: DraftValidationSummary | NoDraftValidation,
) -> DraftMetadata | DraftReadFailure:
    if not fullmatch(r"[0-9a-f]{64}", source_sha256):
        return DraftReadFailure.UNAVAILABLE
    try:
        draft_id = UUID(draft.draft_id)
        head_revision_id = UUID(draft.head_revision_id)
    except ValueError:
        return DraftReadFailure.UNAVAILABLE
    return DraftMetadata(
        draft_id=draft_id,
        visibility="shared",
        head_revision_id=head_revision_id,
        source_sha256=source_sha256,
        created_by=DraftAuthor(draft.issuer, draft.subject),
        head_authored_by=DraftAuthor(actor.issuer, actor.subject),
        validation=validation,
    )
