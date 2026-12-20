from dataclasses import dataclass, field, replace
from enum import StrEnum
from json import loads
from typing import Protocol
from uuid import UUID

from ..contracts import PreparedPortableConnector
from ..draft_validation.models import AbsentOutputSchema, DeclaredOutputSchema, PortableToolDescription, ValidatedManifestSnapshot
from ..drafts import AdministratorDraftAuthor
from ..ports import PortableExecutionError
from ..validation import json_snapshot
from .catalog_models import SavedConfiguration
from .configuration_schema import (
    UnsupportedManagedConfiguration,
    UnsupportedManagedManifest,
    inactive_connector_snapshot,
)
from .models import InactiveConnectorSnapshot
from .revision_strategy import (
    InvalidReplacements, NoRevisionDependencies, RevisionContext, RevisionRequest, TargetRevisionEvidence,
    TargetRevisionPlan, TargetRevisionUnavailable, TargetRevisionWrite,
)
from .inventory_registry import MANAGED_TARGETS
from .target_inventory import TargetInventory
from .pinned_source import EffectivePortablePin
from .readiness_ports import ManagedPortablePreparationRuntime, SavedConfigurationGeneration
from .revision_comparison import RevisionContractComparison, compare_revision_contracts, retains_configuration
from .revision_inspection import CheckedRevision, CheckedRevisionPair, RevisionInspectionFailure


class ExactRevisionInspection(Protocol):
    async def check_exact_pair(
        self, author: AdministratorDraftAuthor, draft_id: UUID, baseline_revision_id: UUID, candidate_revision_id: UUID,
    ) -> CheckedRevisionPair | RevisionInspectionFailure: ...


class RevisionApplyErrorCode(StrEnum):
    CONNECTOR_NOT_FOUND = "portable_connector_not_found"
    CANDIDATE_NOT_FOUND = "portable_candidate_not_found"
    STALE = "portable_active_revision_changed"
    ALREADY_ACTIVE = "portable_candidate_already_active"
    NOT_ELIGIBLE = "portable_revision_apply_not_eligible"
    STATE_CHANGED = "portable_revision_apply_state_changed"
    DRAFTS_DISABLED = "portable_drafts_disabled"
    ASK_POLICY = "portable_revision_apply_ask_policy"
    INCOMPATIBLE = "portable_candidate_incompatible"
    INVALID = "portable_candidate_invalid"
    CONFIGURATION_REJECTED = "portable_candidate_configuration_rejected"
    UNAVAILABLE = "portable_revision_apply_unavailable"
    WRITE_UNCONFIRMED = "portable_revision_apply_write_unconfirmed"


class RevisionApplyError(Exception):
    def __init__(self, code: RevisionApplyErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


@dataclass(frozen=True, slots=True)
class AppliedPortableRevision:
    connector_id: UUID
    previous_active_revision_id: UUID
    active_revision_id: UUID


@dataclass(frozen=True, slots=True)
class RevisionApplySnapshot[Command: RevisionRequest, Review]:
    connector_id: UUID
    active_pin: EffectivePortablePin
    declared_connector_id: str
    tools: tuple[PortableToolDescription, ...]
    publication_revision: int
    configuration: SavedConfigurationGeneration
    configuration_schema_json: str
    targets: TargetInventory
    evidence: TargetRevisionEvidence[Command, Review]


@dataclass(frozen=True, slots=True)
class PreparedRevisionSwitch[Command: RevisionRequest, Review]:
    previous: RevisionApplySnapshot[Command, Review]
    candidate: EffectivePortablePin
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


class PortableRevisionApplication[Command: RevisionRequest, Review]:
    def __init__(
        self,
        store: RevisionApplicationStore[Command, Review],
        inspection: ExactRevisionInspection,
        runtime: ManagedPortablePreparationRuntime,
    ) -> None:
        self._store = store
        self._inspection = inspection
        self._runtime = runtime

    async def apply(self, author: AdministratorDraftAuthor, command: Command) -> AppliedPortableRevision:
        snapshot = await self._store.read_snapshot(command.connector_id)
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
        await self._store.switch(PreparedRevisionSwitch(
            snapshot, EffectivePortablePin(evidence.candidate.revision.receipt, evidence.profile_id), plan.catalog,
            changes,
        ))
        return AppliedPortableRevision(command.connector_id, command.expected_active_revision_id, command.candidate_revision_id)

    async def _prepare_runtime(self, source: str) -> PreparedPortableConnector:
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
        except PortableExecutionError:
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
    evidence = await inspection.check_exact_pair(author, active.draft_id, active.revision_id, command.candidate_revision_id)
    if isinstance(evidence, RevisionInspectionFailure):
        raise RevisionApplyError(_inspection_error(evidence))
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
        baseline_catalog.configuration_schema_json != snapshot.configuration_schema_json
        or baseline_catalog.targets != snapshot.targets
        or not snapshot.evidence.matches(snapshot.targets)
    ):
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
    if baseline.connector_id != snapshot.declared_connector_id or sorted(
        baseline_catalog.tools, key=lambda tool: tool.operation_name,
    ) != sorted(snapshot.tools, key=lambda tool: tool.operation_name):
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
        if snapshot.targets.references or catalog.targets.references or targets.review_id:
            raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
    elif not targets.review_id:
        raise RevisionApplyError(RevisionApplyErrorCode.UNAVAILABLE)
    return RevisionPlan(comparison, catalog, targets)


def _matches_candidate(prepared: PreparedPortableConnector, candidate: CheckedRevision) -> bool:
    if prepared.source != candidate.revision.source or prepared.source_sha256 != candidate.revision.receipt.source_sha256:
        return False
    manifest = prepared.manifest
    expected = candidate.manifest
    metadata = (
        manifest["manifest_version"], manifest["connector_id"], manifest["display_name"],
        manifest["description"], manifest["capability_description"],
    )
    if metadata != (
        expected.manifest_version, expected.connector_id, expected.display_name, expected.description,
        expected.capability_description,
    ) or not MANAGED_TARGETS.matches_candidate(manifest, expected):
        return False
    if json_snapshot(manifest["configuration_schema"]) != json_snapshot(loads(expected.configuration_schema_json)):
        return False
    tools = tuple(
        (tool["operation_name"], tool["description"], json_snapshot(tool["input_schema"]),
         json_snapshot(tool["output_schema"]) if "output_schema" in tool else AbsentOutputSchema(state="absent"))
        for tool in manifest["tools"]
    )
    expected_tools = tuple(
        (tool.operation_name, tool.description, json_snapshot(tool.input_schema),
         json_snapshot(tool.output_schema.json_schema) if isinstance(tool.output_schema, DeclaredOutputSchema) else tool.output_schema)
        for tool in expected.tools
    )
    return sorted(tools, key=lambda tool: tool[0]) == sorted(expected_tools, key=lambda tool: tool[0])
