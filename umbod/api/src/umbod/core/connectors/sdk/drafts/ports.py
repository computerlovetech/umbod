from typing import Protocol
from uuid import UUID

from .models import (
    AdministratorDraftAuthor,
    DraftAppendResult,
    DraftHead,
    DraftPage,
    DraftReceipt,
    DraftRevision,
    DraftValidationSummary,
    StartOfDraftList,
)


class DraftStore(Protocol):
    async def create(self, author: AdministratorDraftAuthor, revision: DraftRevision) -> None: ...

    async def append(
        self, author: AdministratorDraftAuthor, expected_revision_id: UUID, revision: DraftRevision
    ) -> DraftAppendResult: ...

    async def read(self, author: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID) -> DraftRevision: ...

    async def list_drafts(
        self, author: AdministratorDraftAuthor, limit: int, after_draft_id: UUID | StartOfDraftList
    ) -> DraftPage: ...

    async def read_draft(self, author: AdministratorDraftAuthor, draft_id: UUID) -> DraftHead: ...

    async def record_validation(
        self, author: AdministratorDraftAuthor, receipt: DraftReceipt, validation: DraftValidationSummary
    ) -> None: ...
