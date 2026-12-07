from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.connectors.portable.draft_validation import (
    DraftValidationUnavailable,
    PortableDraftValidation,
    ValidationChecks,
    ValidationOutcome,
)
from umbod.core.connectors.portable.draft_validation.models import ValidationStatus
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftReceipt,
    DraftAuthor,
    DraftValidationSummary,
    NoDraftValidation,
    PortableConnectorDrafts,
)

pytestmark = pytest.mark.asyncio

_AUTHOR = DraftAuthor("https://authors.example", "author")
_ADMIN_AUTHOR = AdministratorDraftAuthor(_AUTHOR)
_REVIEWER = AdministratorDraftAuthor(DraftAuthor("https://reviewers.example", "reviewer"))


@dataclass
class _SourceValidator:
    profile_id: str
    result: ValidationOutcome | DraftValidationUnavailable

    async def validate(self, source: str) -> ValidationOutcome:
        if isinstance(self.result, DraftValidationUnavailable):
            raise self.result
        return self.result


@pytest_asyncio.fixture
async def drafts() -> AsyncIterator[PortableConnectorDrafts]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield PortableConnectorDrafts(DatabaseDraftStore(runtime.database))
    finally:
        await runtime.shutdown()


def _outcome(status: ValidationStatus) -> ValidationOutcome:
    return ValidationOutcome(status, ValidationChecks("passed", "passed", "not_checked", "not_checked"), (), False)


@pytest.mark.parametrize("status", ["valid", "invalid", "inconclusive"])
async def test_admin_explicit_validation_records_exact_report(
    drafts: PortableConnectorDrafts, status: ValidationStatus,
) -> None:
    revision = await drafts.create(_ADMIN_AUTHOR, "first")
    validator = _SourceValidator("exact-profile", _outcome(status))
    validation = PortableDraftValidation(drafts, validator, 1)

    report = await validation.validate_revision(_REVIEWER, revision.draft_id, revision.revision_id)

    assert report.revision_id == revision.revision_id
    assert (await drafts.read_draft(_ADMIN_AUTHOR, revision.draft_id)).metadata.validation == DraftValidationSummary(
        report.outcome.status, report.profile_id,
    )


async def test_validation_of_historical_revision_does_not_record_on_head(drafts: PortableConnectorDrafts) -> None:
    revision = await drafts.create(_ADMIN_AUTHOR, "first")
    head = await drafts.save_revision(_ADMIN_AUTHOR, revision.draft_id, revision.revision_id, "second")
    assert isinstance(head, DraftReceipt)
    validation = PortableDraftValidation(drafts, _SourceValidator("profile", _outcome("valid")), 1)

    report = await validation.validate_revision(_REVIEWER, revision.draft_id, revision.revision_id)

    assert report.revision_id == revision.revision_id
    current = await drafts.read_draft(_ADMIN_AUTHOR, revision.draft_id)
    assert current.metadata.head_revision_id == head.revision_id
    assert current.metadata.validation == NoDraftValidation()


async def test_unavailable_validation_does_not_replace_last_report(drafts: PortableConnectorDrafts) -> None:
    revision = await drafts.create(_ADMIN_AUTHOR, "first")
    previous = PortableDraftValidation(drafts, _SourceValidator("previous-profile", _outcome("invalid")), 1)
    await previous.validate_revision(_REVIEWER, revision.draft_id, revision.revision_id)
    validator = _SourceValidator("unavailable-profile", DraftValidationUnavailable())
    validation = PortableDraftValidation(drafts, validator, 1)

    with pytest.raises(DraftValidationUnavailable):
        await validation.validate_revision(_REVIEWER, revision.draft_id, revision.revision_id)

    assert (await drafts.read_draft(_ADMIN_AUTHOR, revision.draft_id)).metadata.validation == DraftValidationSummary(
        "invalid", "previous-profile",
    )
