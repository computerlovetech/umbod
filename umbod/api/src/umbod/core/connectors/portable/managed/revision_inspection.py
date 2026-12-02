from dataclasses import dataclass
from hashlib import sha256
from json import dumps, loads
from typing import Literal
from uuid import UUID

from ..draft_validation import DraftValidationUnavailable, PortableDraftValidation
from ..draft_validation.models import ValidatedManifestSnapshot, ValidatedSource
from ..drafts import (
    MAX_DRAFT_SOURCE_BYTES,
    AdministratorDraftAuthor,
    DraftAuthorRequired,
    DraftReadUnavailable,
    DraftReceipt,
    DraftRevision,
    DraftRevisionNotFound,
    PortableConnectorDrafts,
)
from .catalog_models import SavedConfiguration, UnsavedConfiguration
from .revision_comparison import RevisionContractComparison, compare_revision_contracts


type RevisionSide = Literal["baseline", "candidate"]
type RevisionEvidenceFailure = Literal[
    "revision_not_found", "revision_read_unavailable", "revision_key_mismatch", "source_digest_mismatch",
    "source_invalid", "validation_unavailable", "validation_invalid", "validation_inconclusive", "incomplete_evidence",
    "validation_profile_mismatch",
]


@dataclass(frozen=True, slots=True)
class RevisionInspectionFailure:
    side: RevisionSide
    code: RevisionEvidenceFailure


@dataclass(frozen=True, slots=True)
class RevisionContractEvidence:
    revision: DraftReceipt
    declared_connector_id: str
    manifest_version: Literal[1, 2]


@dataclass(frozen=True, slots=True)
class RevisionInspectionReport:
    baseline: RevisionContractEvidence
    candidate: RevisionContractEvidence
    profile_id: str
    comparison: RevisionContractComparison


@dataclass(frozen=True, slots=True)
class CheckedRevision:
    revision: DraftRevision
    manifest: ValidatedManifestSnapshot


@dataclass(frozen=True, slots=True)
class CheckedRevisionPair:
    baseline: CheckedRevision
    candidate: CheckedRevision
    profile_id: str


class PortableRevisionInspection:
    def __init__(self, drafts: PortableConnectorDrafts, validation: PortableDraftValidation) -> None:
        self._drafts = drafts
        self._validation = validation

    async def inspect(
        self,
        author: AdministratorDraftAuthor,
        draft_id: UUID,
        baseline_revision_id: UUID,
        candidate_revision_id: UUID,
        saved_configuration: SavedConfiguration | UnsavedConfiguration,
    ) -> RevisionInspectionReport | RevisionInspectionFailure:
        checked = await self.check_exact_pair(author, draft_id, baseline_revision_id, candidate_revision_id)
        if isinstance(checked, RevisionInspectionFailure):
            return checked
        baseline, candidate = checked.baseline, checked.candidate
        return RevisionInspectionReport(
            RevisionContractEvidence(baseline.revision.receipt, baseline.manifest.connector_id, baseline.manifest.manifest_version),
            RevisionContractEvidence(candidate.revision.receipt, candidate.manifest.connector_id, candidate.manifest.manifest_version),
            checked.profile_id,
            compare_revision_contracts(baseline.manifest, candidate.manifest, saved_configuration),
        )

    async def check_exact_pair(
        self,
        author: AdministratorDraftAuthor,
        draft_id: UUID,
        baseline_revision_id: UUID,
        candidate_revision_id: UUID,
    ) -> CheckedRevisionPair | RevisionInspectionFailure:
        baseline = await self._read_exact(author, draft_id, baseline_revision_id, "baseline")
        if isinstance(baseline, RevisionInspectionFailure):
            return baseline
        candidate = await self._read_exact(author, draft_id, candidate_revision_id, "candidate")
        if isinstance(candidate, RevisionInspectionFailure):
            return candidate
        profile = self._validation.profile_id
        before = await self._validate(baseline, profile, "baseline")
        if isinstance(before, RevisionInspectionFailure):
            return before
        after = await self._validate(candidate, profile, "candidate")
        if isinstance(after, RevisionInspectionFailure):
            return after
        return CheckedRevisionPair(CheckedRevision(baseline, before), CheckedRevision(candidate, after), profile)

    async def _read_exact(
        self, author: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID, side: RevisionSide,
    ) -> DraftRevision | RevisionInspectionFailure:
        try:
            revision = await self._drafts.read_revision(author, draft_id, revision_id)
        except (DraftRevisionNotFound, DraftAuthorRequired):
            return RevisionInspectionFailure(side, "revision_not_found")
        except DraftReadUnavailable:
            return RevisionInspectionFailure(side, "revision_read_unavailable")
        if revision.receipt.draft_id != draft_id or revision.receipt.revision_id != revision_id:
            return RevisionInspectionFailure(side, "revision_key_mismatch")
        return _check_source(revision, side)

    async def _validate(
        self, revision: DraftRevision, profile: str, side: RevisionSide,
    ) -> ValidatedManifestSnapshot | RevisionInspectionFailure:
        if not profile or self._validation.profile_id != profile:
            return RevisionInspectionFailure(side, "validation_profile_mismatch")
        try:
            report = await self._validation.validate_saved_revision(revision)
        except DraftValidationUnavailable:
            return RevisionInspectionFailure(side, "validation_unavailable")
        if report.profile_id != profile or self._validation.profile_id != profile:
            return RevisionInspectionFailure(side, "validation_profile_mismatch")
        if (report.draft_id, report.revision_id) != (revision.receipt.draft_id, revision.receipt.revision_id):
            return RevisionInspectionFailure(side, "revision_key_mismatch")
        match report.outcome.status:
            case "invalid":
                return RevisionInspectionFailure(side, "validation_invalid")
            case "inconclusive":
                return RevisionInspectionFailure(side, "validation_inconclusive")
        if not isinstance(report.outcome, ValidatedSource) or (
            report.outcome.checks.load != "passed" or report.outcome.checks.manifest != "passed"
        ):
            return RevisionInspectionFailure(side, "incomplete_evidence")
        manifest = report.outcome.manifest
        if not _configuration_evidence_is_object(manifest.configuration_schema_json):
            return RevisionInspectionFailure(side, "incomplete_evidence")
        return manifest


def _configuration_evidence_is_object(raw: str) -> bool:
    try:
        schema = loads(raw)
        if not isinstance(schema, dict):
            return False
        dumps(schema, allow_nan=False)
    except (RecursionError, ValueError):
        return False
    return True


def _check_source(revision: DraftRevision, side: RevisionSide) -> DraftRevision | RevisionInspectionFailure:
    if len(revision.source) > MAX_DRAFT_SOURCE_BYTES:
        return RevisionInspectionFailure(side, "source_invalid")
    try:
        source_bytes = revision.source.encode("utf-8")
    except UnicodeEncodeError:
        return RevisionInspectionFailure(side, "source_invalid")
    if len(source_bytes) > MAX_DRAFT_SOURCE_BYTES or not revision.source.strip():
        return RevisionInspectionFailure(side, "source_invalid")
    if sha256(source_bytes).hexdigest() != revision.receipt.source_sha256:
        return RevisionInspectionFailure(side, "source_digest_mismatch")
    return revision
