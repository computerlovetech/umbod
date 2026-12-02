from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import uuid4

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.connectors.portable.draft_validation import PortableDraftValidation, ValidationChecks, ValidationOutcome
from umbod.core.connectors.portable.draft_validation.models import ValidatedManifestSnapshot, ValidatedSource
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReceipt,
    NoDraftValidation,
    PortableConnectorDrafts,
)
from umbod.core.connectors.portable.managed import ManagedSubmissionConflict, PortableConnectorSubmit
from umbod.core.connectors.portable.managed.models import ManagedConnectorReceipt, PortableConnectorSubmission
from umbod.core.connectors.portable.managed.ports import ManagedSubmissionMissing


@dataclass
class _SourceValidator:
    profile_id: str

    async def validate(self, source: str) -> ValidationOutcome:
        checks = ValidationChecks("passed", "passed", "passed", "not_checked")
        if source != "validated source":
            return ValidationOutcome("invalid", checks, (), False)
        manifest = ValidatedManifestSnapshot(
            manifest_version=1,
            connector_id="connector",
            display_name="Connector",
            description="Portable connector",
            capability_description="Tools for offline connector validation",
            configuration_schema_json='{"additionalProperties":false,"properties":{},"type":"object"}',
            tools=(),
        )
        return ValidatedSource("valid", checks, (), False, manifest)


class _ManagedStore:
    def __init__(self) -> None:
        self.submissions: list[PortableConnectorSubmission] = []
        self.receipts: list[ManagedConnectorReceipt] = []

    async def find_submission(self, revision: DraftReceipt) -> ManagedConnectorReceipt | ManagedSubmissionMissing:
        for submission, receipt in zip(self.submissions, self.receipts, strict=True):
            if submission.revision.draft_id == revision.draft_id:
                if submission.revision != revision:
                    raise ManagedSubmissionConflict()
                return receipt
        return ManagedSubmissionMissing.NOT_SUBMITTED

    async def submit(self, submission: PortableConnectorSubmission) -> ManagedConnectorReceipt:
        self.submissions.append(submission)
        receipt = ManagedConnectorReceipt(uuid4(), submission.revision.revision_id, "inactive")
        self.receipts.append(receipt)
        return receipt


_AUTHOR = AdministratorDraftAuthor(DraftAuthor("https://authors.example", "author"))
_SUBMITTER = AdministratorDraftAuthor(DraftAuthor("https://submitters.example", "submitter"))


@pytest_asyncio.fixture
async def drafts() -> AsyncIterator[PortableConnectorDrafts]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield PortableConnectorDrafts(DatabaseDraftStore(runtime.database))
    finally:
        await runtime.shutdown()


def _submission_service(drafts: PortableConnectorDrafts, store: _ManagedStore) -> PortableConnectorSubmit:
    validation = PortableDraftValidation(drafts, _SourceValidator("profile"), 1)
    return PortableConnectorSubmit(drafts, lambda: validation, store)


@pytest.mark.asyncio
async def test_first_submitter_is_attributed_on_submission_of_exact_non_head_revision(drafts: PortableConnectorDrafts) -> None:
    revision = await drafts.create(_AUTHOR, "validated source")
    next_revision = await drafts.save_revision(_AUTHOR, revision.draft_id, revision.revision_id, "unvalidated source")
    store = _ManagedStore()
    submission = _submission_service(drafts, store)

    receipt = await submission.submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert store.submissions[0].submitted_by == _SUBMITTER.author
    assert receipt.revision_id == revision.revision_id
    assert await submission.submit(_AUTHOR, revision.draft_id, revision.revision_id) == receipt
    with pytest.raises(ManagedSubmissionConflict):
        await submission.submit(_AUTHOR, revision.draft_id, next_revision.revision_id)
    assert len(store.submissions) == 1


@pytest.mark.asyncio
async def test_submission_validation_does_not_record_an_explicit_summary(drafts: PortableConnectorDrafts) -> None:
    revision = await drafts.create(_AUTHOR, "validated source")
    submission = _submission_service(drafts, _ManagedStore())

    await submission.submit(_SUBMITTER, revision.draft_id, revision.revision_id)

    assert (await drafts.read_draft(_AUTHOR, revision.draft_id)).metadata.validation == NoDraftValidation()
