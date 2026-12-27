from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from umbod.core.invocation.policy import ConnectorInvocationPolicyRecord

from ..contracts import PreparedSdkConnector
from ..draft_validation.models import ValidatedManifestSnapshot, validated_manifest_snapshot
from ..drafts import AdministratorDraftAuthor, DraftReceipt
from ..installed.models import InstalledOrigin, SourceOrigin
from ..ports import SdkExecutionError
from ..source import ConnectorSource
from ..validation import check_manifest_handlers, json_snapshot, read_manifest
from .catalog_models import SavedConfiguration
from .configuration_schema import (
    UnsupportedManagedConfiguration,
    UnsupportedManagedManifest,
    inactive_connector_snapshot,
    supports_managed_manifest,
)
from .models import InactiveConnectorSnapshot
from .revision_strategy import (
    InvalidReplacements, NoRevisionDependencies, RevisionContext, RevisionRequest, TargetRevisionEvidence,
    TargetRevisionPlan, TargetRevisionUnavailable, TargetRevisionWrite,
)
from .inventory_registry import MANAGED_TARGETS
from .pinned_source import EffectiveSdkPin
from .readiness_ports import ManagedSdkPreparationRuntime, SavedConfigurationGeneration
from .revision_comparison import RevisionContractComparison, compare_revision_contracts, retains_configuration
from .revision_inspection import CheckedRevision, CheckedRevisionPair, RevisionInspectionFailure


class ExactRevisionInspection(Protocol):
    async def check_exact_pair(
        self, author: AdministratorDraftAuthor, draft_id: UUID, baseline_revision_id: UUID, candidate_revision_id: UUID,
    ) -> CheckedRevisionPair | RevisionInspectionFailure: ...


class ApplicationRevisionInspection(ExactRevisionInspection, Protocol):
    @property
    def profile_id(self) -> str: ...


class RevisionApplyErrorCode(StrEnum):
    CONNECTOR_NOT_FOUND = "sdk_connector_not_found"
    CANDIDATE_NOT_FOUND = "sdk_candidate_not_found"
    STALE = "sdk_active_revision_changed"
    ALREADY_ACTIVE = "sdk_candidate_already_active"
    NOT_ELIGIBLE = "sdk_revision_apply_not_eligible"
    STATE_CHANGED = "sdk_revision_apply_state_changed"
    DRAFTS_DISABLED = "sdk_drafts_disabled"
    ASK_POLICY = "sdk_revision_apply_ask_policy"
    INCOMPATIBLE = "sdk_candidate_incompatible"
    INVALID = "sdk_candidate_invalid"
    CONFIGURATION_REJECTED = "sdk_candidate_configuration_rejected"
    UNAVAILABLE = "sdk_revision_apply_unavailable"
    WRITE_UNCONFIRMED = "sdk_revision_apply_write_unconfirmed"


class RevisionApplyError(Exception):
    def __init__(self, code: RevisionApplyErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


@dataclass(frozen=True, slots=True)
class AppliedSdkRevision:
    connector_id: UUID
    previous_active_revision_id: UUID
    active_revision_id: UUID


@dataclass(frozen=True, slots=True)
class RevisionApplySnapshot[Command: RevisionRequest, Review]:
    connector_id: UUID
    active_pin: EffectiveSdkPin
    catalog: InactiveConnectorSnapshot
    publication_revision: int
    configuration: SavedConfigurationGeneration
    evidence: TargetRevisionEvidence[Command, Review]
    origin: SourceOrigin
    installed_policies: tuple[ConnectorInvocationPolicyRecord, ...]

    def matches(self, other: "RevisionApplySnapshot[Command, Review]") -> bool:
        return (
            self == other
            and self.catalog.capabilities.matches(other.catalog.capabilities)
            and json_snapshot(self.configuration.values) == json_snapshot(other.configuration.values)
        )


@dataclass(frozen=True, slots=True)
class PreparedRevisionSwitch[Command: RevisionRequest, Review]:
    previous: RevisionApplySnapshot[Command, Review]
    candidate: EffectiveSdkPin
    catalog: InactiveConnectorSnapshot = field(repr=False)
    changes: TargetRevisionWrite = field(repr=False)


@dataclass(frozen=True, slots=True)
class RevisionPlan[Command: RevisionRequest, Review]:
    comparison: RevisionContractComparison
    catalog: InactiveConnectorSnapshot = field(repr=False)
    targets: TargetRevisionPlan[Command, Review]


class RevisionApplicationStore[Command: RevisionRequest, Review](Protocol):
    async def read_snapshot(self, connector_id: UUID) -> RevisionApplySnapshot[Command, Review]: ...

    async def switch(self, revision: PreparedRevisionSwitch[Command, Review]) -> None: ...


class SdkRevisionApplication[Command: RevisionRequest, Review]:
    def __init__(
        self,
        store: RevisionApplicationStore[Command, Review],
        inspection: ApplicationRevisionInspection,
        runtime: ManagedSdkPreparationRuntime,
    ) -> None:
        self._store = store
        self._inspection = inspection
        self._runtime = runtime

    async def apply(self, author: AdministratorDraftAuthor, command: Command) -> AppliedSdkRevision:
        snapshot = await self._store.read_snapshot(command.connector_id)
        if any(policy.mode == "ask" for policy in snapshot.installed_policies):
            raise RevisionApplyError(RevisionApplyErrorCode.ASK_POLICY)
        evidence = await check_revision_evidence(self._inspection, author, command, snapshot)
        plan = plan_revision(snapshot, evidence)
        if isinstance(plan, RevisionContractComparison):
            if "saved_configuration_rejected" in plan.blockers:
                raise RevisionApplyError(RevisionApplyErrorCode.CONFIGURATION_REJECTED)
            raise RevisionApplyError(RevisionApplyErrorCode.INCOMPATIBLE)
        if plan.targets.review_id != command.review_id:
            raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
        changes = plan.targets.prepare(command)
        if isinstance(changes, InvalidReplacements):
            raise RevisionApplyError(RevisionApplyErrorCode.INCOMPATIBLE)
        await self._check_runtime(evidence.candidate, SavedConfiguration(snapshot.configuration.values))
        if self._inspection.profile_id != evidence.profile_id:
            raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
        await self._store.switch(PreparedRevisionSwitch(
            snapshot, EffectiveSdkPin(evidence.candidate.revision.receipt, evidence.profile_id), plan.catalog,
            changes,
        ))
        return AppliedSdkRevision(command.connector_id, command.expected_active_revision_id, command.candidate_revision_id)

    async def _prepare_runtime(self, source: ConnectorSource) -> PreparedSdkConnector:
        try:
            return await self._runtime.prepare(source)
        except Exception:
            failure = RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
        raise failure from None

    async def _check_runtime(self, candidate: CheckedRevision, configuration: SavedConfiguration) -> None:
        prepared = await self._prepare_runtime(candidate.revision.source)
        if not _matches_candidate(prepared, candidate):
            raise RevisionApplyError(RevisionApplyErrorCode.INVALID)
        try:
            checked = await self._runtime.check_configuration(prepared, dict(configuration.values))
        except SdkExecutionError:
            failure = RevisionApplyErrorCode.UNAVAILABLE
        else:
            if checked.valid:
                return
            failure = RevisionApplyErrorCode.CONFIGURATION_REJECTED
        raise RevisionApplyError(failure) from None


async def check_revision_evidence[Command: RevisionRequest, Review](
    inspection: ExactRevisionInspection,
    author: AdministratorDraftAuthor,
    command: RevisionRequest,
    snapshot: RevisionApplySnapshot[Command, Review],
) -> CheckedRevisionPair:
    active = snapshot.active_pin.revision
    if active.revision_id != command.expected_active_revision_id:
        raise RevisionApplyError(RevisionApplyErrorCode.STALE)
    if active.revision_id == command.candidate_revision_id:
        raise RevisionApplyError(RevisionApplyErrorCode.ALREADY_ACTIVE)
    origin = snapshot.origin
    if isinstance(origin, InstalledOrigin):
        if not origin.selected or origin.connector_id != command.connector_id or origin.draft_id != active.draft_id:
            raise RevisionApplyError(RevisionApplyErrorCode.NOT_ELIGIBLE)
        if not isinstance(origin.candidate, DraftReceipt) or origin.candidate.revision_id != command.candidate_revision_id:
            raise RevisionApplyError(RevisionApplyErrorCode.CANDIDATE_NOT_FOUND)
    evidence = await inspection.check_exact_pair(author, active.draft_id, active.revision_id, command.candidate_revision_id)
    if isinstance(evidence, RevisionInspectionFailure):
        raise RevisionApplyError(_inspection_error(evidence))
    if isinstance(origin, InstalledOrigin) and evidence.candidate.revision.receipt != origin.candidate:
        raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
    if evidence.baseline.revision.receipt != active:
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
    return evidence


def _inspection_error(failure: RevisionInspectionFailure) -> RevisionApplyErrorCode:
    if failure.code == "revision_not_found" and failure.side == "candidate":
        return RevisionApplyErrorCode.CANDIDATE_NOT_FOUND
    if failure.side == "candidate" and failure.code in ("validation_invalid", "source_invalid"):
        return RevisionApplyErrorCode.INVALID
    return RevisionApplyErrorCode.UNAVAILABLE


def _check_baseline_catalog[Command: RevisionRequest, Review](
    snapshot: RevisionApplySnapshot[Command, Review], baseline: ValidatedManifestSnapshot,
) -> None:
    try:
        baseline_catalog = inactive_connector_snapshot(baseline)
    except (UnsupportedManagedManifest, UnsupportedManagedConfiguration):
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None
    if (
        baseline_catalog != snapshot.catalog
        or not baseline_catalog.capabilities.matches(snapshot.catalog.capabilities)
        or not snapshot.evidence.matches(snapshot.catalog.targets)
    ):
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)


def plan_revision[Command: RevisionRequest, Review](
    snapshot: RevisionApplySnapshot[Command, Review], pair: CheckedRevisionPair,
) -> RevisionPlan[Command, Review] | RevisionContractComparison:
    baseline, candidate = pair.baseline.manifest, pair.candidate.manifest
    _check_baseline_catalog(snapshot, baseline)
    configuration = SavedConfiguration(snapshot.configuration.values)
    comparison = compare_revision_contracts(baseline, candidate, configuration)
    if not comparison.no_static_blockers:
        return comparison
    catalog = inactive_connector_snapshot(candidate)
    if comparison.configuration.saved_configuration == "not_required" and not retains_configuration(
        catalog.configuration_schema_json, configuration,
    ):
        return replace(
            comparison, configuration=replace(comparison.configuration, saved_configuration="rejected"),
            blockers=("saved_configuration_rejected",),
        )
    context = RevisionContext(
        pair, catalog.targets, snapshot.connector_id, snapshot.configuration.generation, snapshot.publication_revision,
    )
    try:
        targets = snapshot.evidence.plan(context)
    except TargetRevisionUnavailable:
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE) from None
    if isinstance(targets.review, NoRevisionDependencies):
        if snapshot.catalog.targets.references or catalog.targets.references or targets.review_id:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
    elif not targets.review_id:
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
    return RevisionPlan(comparison, catalog, targets)


def _matches_candidate(prepared: PreparedSdkConnector, candidate: CheckedRevision) -> bool:
    if prepared.source != candidate.revision.source or prepared.source_sha256 != candidate.revision.receipt.source_sha256:
        return False
    try:
        manifest = read_manifest(prepared.manifest)
        check_manifest_handlers(manifest)
        actual = validated_manifest_snapshot(manifest)
        return (
            supports_managed_manifest(actual)
            and MANAGED_TARGETS.matches_candidate(manifest, candidate.manifest)
            and json_snapshot(actual.model_dump()) == json_snapshot(candidate.manifest.model_dump())
        )
    except (SdkExecutionError, ValueError, RecursionError):
        return False
