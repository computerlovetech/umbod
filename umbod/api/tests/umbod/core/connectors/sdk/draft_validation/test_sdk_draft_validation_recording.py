from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
import pytest_asyncio

from tests.persistence_runtime import prepared_inmemory_runtime
from umbod.core.connectors.sdk.draft_validation import (
    DraftValidationUnavailable,
    SdkDraftValidation,
    ValidationChecks,
    ValidationOutcome,
)
from umbod.core.connectors.sdk.draft_validation.models import ValidationStatus
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftReceipt,
    DraftRevision,
    DraftAuthor,
    DraftValidationSummary,
    NoDraftValidation,
    SdkConnectorDrafts,
)

from umbod.core.connectors.sdk.source import ConnectorSource, make_source

pytestmark = pytest.mark.asyncio

_AUTHOR = DraftAuthor("https://authors.example", "author")
_ADMIN_AUTHOR = AdministratorDraftAuthor(_AUTHOR)
_REVIEWER = AdministratorDraftAuthor(DraftAuthor("https://reviewers.example", "reviewer"))


@dataclass
class _SourceValidator:
    profile_id: str
    result: ValidationOutcome | DraftValidationUnavailable

    async def validate(self, source: ConnectorSource) -> ValidationOutcome:
        if isinstance(self.result, DraftValidationUnavailable):
            raise self.result
        return self.result


@pytest_asyncio.fixture
async def drafts() -> AsyncIterator[SdkConnectorDrafts]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield SdkConnectorDrafts(DatabaseDraftStore(runtime.database))
    finally:
        await runtime.shutdown()


def _outcome(status: ValidationStatus) -> ValidationOutcome:
    return ValidationOutcome(status, ValidationChecks("passed", "passed", "not_checked", "not_checked"), (), False)


@pytest.mark.parametrize("status", ["valid", "invalid", "inconclusive"])
async def test_admin_explicit_validation_records_exact_report(
    drafts: SdkConnectorDrafts, status: ValidationStatus,
) -> None:
    revision = await drafts.create(_ADMIN_AUTHOR, "first")
    validator = _SourceValidator("exact-profile", _outcome(status))
    validation = SdkDraftValidation(drafts, validator, 1)

    report = await validation.validate_revision(_REVIEWER, revision.draft_id, revision.revision_id)

    assert report.revision_id == revision.revision_id
    assert (await drafts.read_draft(_ADMIN_AUTHOR, revision.draft_id)).metadata.validation == DraftValidationSummary(
        report.outcome.status, report.profile_id,
    )


async def test_validation_of_historical_revision_does_not_record_on_head(drafts: SdkConnectorDrafts) -> None:
    revision = await drafts.create(_ADMIN_AUTHOR, "first")
    head = await drafts.save_revision(_ADMIN_AUTHOR, revision.draft_id, revision.revision_id, "second")
    assert isinstance(head, DraftReceipt)
    validation = SdkDraftValidation(drafts, _SourceValidator("profile", _outcome("valid")), 1)

    report = await validation.validate_revision(_REVIEWER, revision.draft_id, revision.revision_id)

    assert report.revision_id == revision.revision_id
    current = await drafts.read_draft(_ADMIN_AUTHOR, revision.draft_id)
    assert current.metadata.head_revision_id == head.revision_id
    assert current.metadata.validation == NoDraftValidation()


async def test_validation_rejects_replaced_asset_before_running_validator(drafts: SdkConnectorDrafts) -> None:
    receipt = await drafts.create(_ADMIN_AUTHOR, make_source("entry", {"message.txt": "original"}))
    replaced = DraftRevision(receipt, make_source("entry", {"message.txt": "changed"}))
    validation = SdkDraftValidation(drafts, _SourceValidator("profile", _outcome("valid")), 1)

    with pytest.raises(DraftValidationUnavailable):
        await validation.validate_saved_revision(replaced)


async def test_unavailable_validation_does_not_replace_last_report(drafts: SdkConnectorDrafts) -> None:
    revision = await drafts.create(_ADMIN_AUTHOR, "first")
    previous = SdkDraftValidation(drafts, _SourceValidator("previous-profile", _outcome("invalid")), 1)
    await previous.validate_revision(_REVIEWER, revision.draft_id, revision.revision_id)
    validator = _SourceValidator("unavailable-profile", DraftValidationUnavailable())
    validation = SdkDraftValidation(drafts, validator, 1)

    with pytest.raises(DraftValidationUnavailable):
        await validation.validate_revision(_REVIEWER, revision.draft_id, revision.revision_id)

    assert (await drafts.read_draft(_ADMIN_AUTHOR, revision.draft_id)).metadata.validation == DraftValidationSummary(
        "invalid", "previous-profile",
    )
