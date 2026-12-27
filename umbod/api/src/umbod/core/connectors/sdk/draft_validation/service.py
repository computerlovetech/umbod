from asyncio import Semaphore
from uuid import UUID

from ..drafts import AdministratorDraftAuthor, DraftRevision, DraftValidationSummary, SdkConnectorDrafts
from ..source import InvalidConnectorSource, as_bundle, source_digest
from .models import DraftValidationReport, ValidatedSource
from .ports import DraftSourceValidator, DraftValidationUnavailable


class SdkDraftValidation:
    def __init__(
        self, drafts: SdkConnectorDrafts, validator: DraftSourceValidator, max_concurrent_validations: int
    ) -> None:
        if max_concurrent_validations < 1:
            raise ValueError("At least one concurrent draft validation is required")
        self._drafts = drafts
        self._validator = validator
        self._slots = Semaphore(max_concurrent_validations)

    @property
    def profile_id(self) -> str:
        return self._validator.profile_id

    async def validate_revision(
        self, caller: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID
    ) -> DraftValidationReport:
        revision = await self._drafts.read_revision(caller, draft_id, revision_id)
        report = await self.validate_saved_revision(revision)
        await self._drafts.record_validation(
            caller, revision.receipt, DraftValidationSummary(report.outcome.status, report.profile_id),
        )
        return report

    async def validate_delivery(self, revision: DraftRevision) -> DraftValidationReport:
        profile = self.profile_id
        report = await self.validate_saved_revision(revision)
        outcome = report.outcome
        if outcome.status == "invalid":
            return report
        if (
            not profile.strip() or profile != report.profile_id or profile != self.profile_id
            or (report.draft_id, report.revision_id) != (revision.receipt.draft_id, revision.receipt.revision_id)
            or not isinstance(outcome, ValidatedSource) or outcome.status != "valid"
            or outcome.checks.load != "passed" or outcome.checks.manifest != "passed"
            or outcome.checks.handler_imports not in ("passed", "warnings")
        ):
            raise DraftValidationUnavailable("Could not confirm offline validation for submission")
        return report

    async def validate_saved_revision(self, revision: DraftRevision) -> DraftValidationReport:
        try:
            digest = source_digest(as_bundle(revision.source)).hex()
        except InvalidConnectorSource:
            raise DraftValidationUnavailable("Invalid saved connector source") from None
        if digest != revision.receipt.source_sha256:
            raise DraftValidationUnavailable("Saved connector source does not match the revision")
        if self._slots.locked():
            raise DraftValidationUnavailable("The draft validator is busy")
        async with self._slots:
            outcome = await self._validator.validate(revision.source)
        receipt = revision.receipt
        return DraftValidationReport(receipt.draft_id, receipt.revision_id, self.profile_id, outcome)
