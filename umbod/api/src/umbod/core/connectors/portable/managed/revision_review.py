from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum, auto
from typing import Protocol
from uuid import UUID

from umbod.core.invocation.policy import ConnectorInvocationPolicyRecord

from ..drafts import AdministratorDraftAuthor
from .catalog_models import SavedConfiguration
from .revision_application import (
    ApplyPortableRevision,
    ExactRevisionInspection,
    RevisionApplyError,
    RevisionApplyErrorCode,
    RevisionApplySnapshot,
    check_baseline_catalog,
    check_revision_evidence,
    compare_checked_configuration,
)
from .revision_comparison import RevisionContractComparison


class CandidateAvailability(Enum):
    NO_CANDIDATE = auto()


@dataclass(frozen=True, slots=True)
class PortableRevisionStatus:
    active_revision_id: UUID
    candidate: UUID | CandidateAvailability
    published: bool
    authoring_enabled: bool


class RevisionStatusReader(Protocol):
    async def read_status(self, connector_id: UUID, *, authoring_enabled: bool) -> PortableRevisionStatus: ...


@dataclass(frozen=True, slots=True)
class RevisionReviewSnapshot:
    application: RevisionApplySnapshot
    configuration_schema_json: str
    policies: tuple[ConnectorInvocationPolicyRecord, ...]


class RevisionReviewReader(Protocol):
    async def read_review_snapshot(self, connector_id: UUID) -> RevisionReviewSnapshot: ...


@dataclass(frozen=True, slots=True)
class PortableRevisionReviewReport:
    active_revision_id: UUID
    candidate_revision_id: UUID
    comparison: RevisionContractComparison
    ask_operation_names: tuple[str, ...]


class PortableRevisionReview:
    def __init__(
        self,
        store: RevisionReviewReader,
        inspection: ExactRevisionInspection,
        authoring_enabled: Callable[[], Awaitable[bool]],
    ) -> None:
        self._store = store
        self._inspection = inspection
        self._authoring_enabled = authoring_enabled

    async def inspect(
        self, author: AdministratorDraftAuthor, command: ApplyPortableRevision,
    ) -> PortableRevisionReviewReport:
        await self._require_authoring()
        snapshot = await self._store.read_review_snapshot(command.connector_id)
        checked = await check_revision_evidence(self._inspection, author, command, snapshot.application)
        baseline, candidate = checked.baseline.manifest, checked.candidate.manifest
        catalog = check_baseline_catalog(snapshot.application, baseline)
        if catalog.configuration_schema_json != snapshot.configuration_schema_json:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
        comparison = compare_checked_configuration(baseline, candidate, SavedConfiguration(snapshot.application.configuration.values))
        await self._require_authoring()
        current = await self._store.read_review_snapshot(command.connector_id)
        if current.application.active_pin.revision.revision_id != command.expected_active_revision_id:
            raise RevisionApplyError(RevisionApplyErrorCode.STALE)
        if current != snapshot:
            raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
        return PortableRevisionReviewReport(
            command.expected_active_revision_id, command.candidate_revision_id, comparison,
            tuple(policy.key.operation_name for policy in snapshot.policies if policy.mode == "ask"),
        )

    async def _require_authoring(self) -> None:
        if not await self._authoring_enabled():
            raise RevisionApplyError(RevisionApplyErrorCode.DRAFTS_DISABLED)
