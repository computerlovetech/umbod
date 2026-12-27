from uuid import UUID, uuid4

from umbod.core.callers import LOCAL_DEVELOPMENT_ISSUER, AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity, UnavailableSubject

from ..source import MAX_DRAFT_SOURCE_BYTES as MAX_DRAFT_SOURCE_BYTES
from ..source import ConnectorSource, InvalidConnectorSource, as_bundle, source_digest
from .errors import DraftAuthorRequired, InvalidDraftSource
from .models import (
    AdministratorDraftAuthor,
    DraftAppendResult,
    DraftAuthor,
    DraftHead,
    DraftPage,
    DraftReceipt,
    DraftRevision,
    DraftValidationSummary,
    StartOfDraftList,
)
from .ports import DraftStore

type DraftListCursorInput = UUID | None


class SdkConnectorDrafts:
    def __init__(self, store: DraftStore) -> None:
        self._store = store

    async def create(self, caller: AdministratorDraftAuthor, source: ConnectorSource) -> DraftReceipt:
        revision = _new_revision(uuid4(), source)
        await self._store.create(caller, revision)
        return revision.receipt

    async def save_revision(
        self, caller: AdministratorDraftAuthor, draft_id: UUID, expected_revision_id: UUID, source: ConnectorSource
    ) -> DraftAppendResult:
        revision = _new_revision(draft_id, source)
        return await self._store.append(caller, expected_revision_id, revision)

    async def read_revision(
        self, caller: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID
    ) -> DraftRevision:
        return await self._store.read(caller, draft_id, revision_id)

    async def list_drafts(
        self, caller: AdministratorDraftAuthor, limit: int, after_draft_id: DraftListCursorInput
    ) -> DraftPage:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Draft page size must be between 1 and 100")
        cursor = StartOfDraftList() if after_draft_id is None else after_draft_id
        return await self._store.list_drafts(caller, limit, cursor)

    async def read_draft(self, caller: AdministratorDraftAuthor, draft_id: UUID) -> DraftHead:
        return await self._store.read_draft(caller, draft_id)

    async def record_validation(
        self, caller: AdministratorDraftAuthor, receipt: DraftReceipt, validation: DraftValidationSummary
    ) -> None:
        await self._store.record_validation(caller, receipt, validation)


def require_draft_author(caller: CallerContext, *, allow_local_development: bool) -> DraftAuthor:
    author = _draft_author_from_identity(caller.subject)
    if author.issuer == LOCAL_DEVELOPMENT_ISSUER:
        if (
            allow_local_development
            and caller.authentication in {AuthenticationProvenance.LOCAL_SIMULATION, AuthenticationProvenance.LOCAL_TEST}
            and author.subject == author.subject.strip()
        ):
            return author
    elif caller.authentication in {
        AuthenticationProvenance.UPSTREAM_VERIFIED,
        AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED,
    }:
        return author
    raise DraftAuthorRequired("An authenticated author is required")


def _draft_author_from_identity(subject: SubjectIdentity | UnavailableSubject) -> DraftAuthor:
    if (
        not isinstance(subject, SubjectIdentity)
        or not isinstance(subject.issuer, DeclaredIssuer)
        or not subject.issuer.value.strip()
        or not subject.subject.strip()
    ):
        raise DraftAuthorRequired("An authenticated author is required")
    return DraftAuthor(issuer=subject.issuer.value, subject=subject.subject)


def _new_revision(draft_id: UUID, source: ConnectorSource) -> DraftRevision:
    try:
        digest = source_digest(as_bundle(source)).hex()
    except InvalidConnectorSource:
        raise InvalidDraftSource("Invalid connector source or supporting files") from None
    return DraftRevision(
        receipt=DraftReceipt(draft_id=draft_id, revision_id=uuid4(), source_sha256=digest),
        source=source,
    )
