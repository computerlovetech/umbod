from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum, StrEnum, auto
from typing import Protocol
from uuid import UUID

from umbod.core.invocation.policy import ConnectorInvocationPolicyRecord

from ..drafts import AdministratorDraftAuthor
from .revision_strategy import NoRevisionDependencies, RevisionRequest
from .revision_application import (
    ExactRevisionInspection,
    RevisionApplyError,
    RevisionApplyErrorCode,
    RevisionApplySnapshot,
    RevisionPlan,
    check_revision_evidence,
    plan_revision,
)
from .revision_comparison import RevisionContractComparison


class RevisionDisposition(StrEnum):
    BLOCKED = "blocked"
    DIRECT = "direct"
    BROWSER_REVIEW = "browser_review"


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
class RevisionReviewSnapshot[Command: RevisionRequest, Review]:
    application: RevisionApplySnapshot[Command, Review]
    policies: tuple[ConnectorInvocationPolicyRecord, ...]


class RevisionReviewReader[Command: RevisionRequest, Review](Protocol):
    async def read_review_snapshot(self, connector_id: UUID) -> RevisionReviewSnapshot[Command, Review]: ...


@dataclass(frozen=True, slots=True)
class PortableRevisionReviewReport[Review]:
    active_revision_id: UUID
    candidate_revision_id: UUID
    comparison: RevisionContractComparison
    ask_operation_names: tuple[str, ...]
    dependencies: Review | NoRevisionDependencies
    review_id: str

    @property
    def disposition(self) -> RevisionDisposition:
        if self.ask_operation_names or not self.comparison.no_static_blockers:
            return RevisionDisposition.BLOCKED
        if isinstance(self.dependencies, NoRevisionDependencies):
            return RevisionDisposition.DIRECT
        return RevisionDisposition.BROWSER_REVIEW


class PortableRevisionReview[Command: RevisionRequest, Review]:
    def __init__(
        self,
        store: RevisionReviewReader[Command, Review],
        inspection: ExactRevisionInspection,
        authoring_enabled: Callable[[], Awaitable[bool]],
    ) -> None:
        self._store = store
        self._inspection = inspection
        self._authoring_enabled = authoring_enabled

    async def inspect(
        self, author: AdministratorDraftAuthor, command: Command,
    ) -> PortableRevisionReviewReport[Review]:
        await self._require_authoring()
        snapshot = await self._store.read_review_snapshot(command.connector_id)
        checked = await check_revision_evidence(self._inspection, author, command, snapshot.application)
        plan = plan_revision(snapshot.application, checked)
        await self._require_authoring()
        current = await self._store.read_review_snapshot(command.connector_id)
        if current.application.active_pin.revision.revision_id != command.expected_active_revision_id:
            raise RevisionApplyError(RevisionApplyErrorCode.STALE)
        if current != snapshot:
            raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
        return PortableRevisionReviewReport(
            command.expected_active_revision_id, command.candidate_revision_id,
            plan.comparison if isinstance(plan, RevisionPlan) else plan,
            tuple(policy.key.operation_name for policy in snapshot.policies if policy.mode == "ask"),
            plan.targets.review if isinstance(plan, RevisionPlan) else NoRevisionDependencies(),
            plan.targets.review_id if isinstance(plan, RevisionPlan) else "",
        )

    async def _require_authoring(self) -> None:
        if not await self._authoring_enabled():
            raise RevisionApplyError(RevisionApplyErrorCode.DRAFTS_DISABLED)
