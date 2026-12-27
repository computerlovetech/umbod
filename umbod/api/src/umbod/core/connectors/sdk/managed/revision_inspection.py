from dataclasses import dataclass
from json import dumps, loads
from typing import Literal, Protocol
from uuid import UUID

from umbod.core.persistence import (
    AllFields, AllOf, Database, Equals, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError,
    Query, ReadSession, Unordered,
)
from umbod.core.system_settings.store import sdk_authoring_disabled_in_session

from ..draft_validation import DraftValidationUnavailable, SdkDraftValidation
from ..draft_validation.models import ValidatedManifestSnapshot, ValidatedSource
from ..drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthorRequired,
    DraftReadUnavailable,
    DraftReceipt,
    DraftRevision,
    DraftRevisionNotFound,
    SdkConnectorDrafts,
)
from ..drafts.schema import REVISION_VALIDATION_TABLE, VALIDATION_DRAFT_ID, VALIDATION_REVISION_ID
from ..installed.models import InstalledOrigin, InstalledOriginUnavailable
from ..installed.queries import SYSTEM_ISSUER, SYSTEM_SUBJECT, installed_origin, read_installed_revision
from ..source import InvalidConnectorSource, as_bundle, source_digest
from .catalog_models import SavedConfiguration, UnsavedConfiguration
from .capabilities import ManagedCapabilities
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
    manifest_version: Literal[2, 3]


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


async def valid_delivery(session: ReadSession, receipt: DraftReceipt, profile_id: str) -> bool:
    validation = await session.find_one(
        REVISION_VALIDATION_TABLE,
        Query(AllOf((
            Equals(VALIDATION_DRAFT_ID, str(receipt.draft_id)),
            Equals(VALIDATION_REVISION_ID, str(receipt.revision_id)),
        )), AllFields(), Unordered()),
    )
    return validation is not None and (
        validation.status, validation.profile_id, validation.issuer, validation.subject,
    ) == ("valid", profile_id, SYSTEM_ISSUER, SYSTEM_SUBJECT)


class _RevisionReader(Protocol):
    async def read_exact(
        self, author: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID, side: RevisionSide, /,
    ) -> DraftRevision: ...


@dataclass(frozen=True, slots=True)
class _SharedRevisionReader:
    drafts: SdkConnectorDrafts

    async def read_exact(
        self, author: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID, _side: RevisionSide, /,
    ) -> DraftRevision:
        return await self.drafts.read_revision(author, draft_id, revision_id)


@dataclass(frozen=True, slots=True)
class _ManagedRevisionReader:
    database: Database
    drafts: SdkConnectorDrafts
    validation: SdkDraftValidation

    async def read_exact(
        self, author: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID, side: RevisionSide,
    ) -> DraftRevision:
        if not isinstance(author, AdministratorDraftAuthor):
            raise DraftAuthorRequired()
        try:
            async with self.database.read_session() as session:
                origin = await installed_origin(session, draft_id)
                if isinstance(origin, InstalledOrigin):
                    revision = await read_installed_revision(session, draft_id, revision_id)
                    if not origin.selected or (origin.candidate == revision.receipt) != (side == "candidate"):
                        raise DraftRevisionNotFound()
                    if side == "candidate" and not await valid_delivery(session, revision.receipt, self.validation.profile_id):
                        raise DraftReadUnavailable()
                    return revision
                if await sdk_authoring_disabled_in_session(session):
                    raise DraftAuthorRequired()
        except (InstalledOriginUnavailable, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError):
            raise DraftReadUnavailable() from None
        return await self.drafts.read_revision(author, draft_id, revision_id)


class SdkRevisionInspection:
    def __init__(self, drafts: SdkConnectorDrafts | _RevisionReader, validation: SdkDraftValidation) -> None:
        self._reader: _RevisionReader = _SharedRevisionReader(drafts) if isinstance(drafts, SdkConnectorDrafts) else drafts
        self._validation = validation

    @property
    def profile_id(self) -> str:
        return self._validation.profile_id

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
            revision = await self._reader.read_exact(author, draft_id, revision_id, side)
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
            or report.outcome.checks.handler_imports not in ("passed", "warnings")
        ):
            return RevisionInspectionFailure(side, "incomplete_evidence")
        try:
            manifest = ValidatedManifestSnapshot.model_validate(report.outcome.manifest.model_dump())
            capabilities = ManagedCapabilities.from_manifest(manifest)
        except ValueError:
            return RevisionInspectionFailure(side, "incomplete_evidence")
        if side == "baseline" and not capabilities.supported:
            return RevisionInspectionFailure(side, "incomplete_evidence")
        if not _configuration_evidence_is_object(manifest.configuration_schema_json):
            return RevisionInspectionFailure(side, "incomplete_evidence")
        return manifest


def managed_revision_inspection(database: Database, validation: SdkDraftValidation) -> SdkRevisionInspection:
    drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
    return SdkRevisionInspection(_ManagedRevisionReader(database, drafts, validation), validation)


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
    try:
        digest = source_digest(as_bundle(revision.source)).hex()
    except InvalidConnectorSource:
        return RevisionInspectionFailure(side, "source_invalid")
    if digest != revision.receipt.source_sha256:
        return RevisionInspectionFailure(side, "source_digest_mismatch")
    return revision
