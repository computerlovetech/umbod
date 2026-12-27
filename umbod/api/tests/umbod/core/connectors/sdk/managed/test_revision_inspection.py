from asyncio import Event, create_task, wait_for
from collections.abc import AsyncIterator
from dataclasses import replace
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import JsonValue

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.sdk_inputs import task_schema
from umbod.core.connectors.sdk.draft_validation import (
    DraftDiagnostic,
    DraftValidationUnavailable,
    SdkDraftValidation,
    ValidationChecks,
    ValidationOutcome,
)
from umbod.core.connectors.sdk.draft_validation.models import (
    AbsentOutputSchema,
    DeclaredOutputSchema,
    ValidatedManifestSnapshot,
    ValidatedPromptSnapshot,
    ValidatedSource,
    ValidatedToolSnapshot,
)
from umbod.core.connectors.sdk.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReadUnavailable,
    DraftReceipt,
    DraftRevision,
    DraftValidationSummary,
    SdkConnectorDrafts,
)
from umbod.core.connectors.sdk.drafts.schema import DRAFT_TABLE, REVISION_TABLE, DraftRow, RevisionRow
from umbod.core.connectors.sdk.managed import (
    DatabaseManagedConnectorStore,
    ManagedConnectorReceipt,
    SdkConnectorSubmit,
    SdkRevisionInspection,
    RevisionInspectionFailure,
    RevisionInspectionReport,
)
from umbod.core.connectors.sdk.managed.catalog_models import ManagedInventoryAvailable, SavedConfiguration, UnsavedConfiguration
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.revision_comparison import (
    ConfigurationComparison,
    ConfigurationSchemaChange,
    ToolPolicyBlocker,
    UnchangedConfigurationSchema,
)
from umbod.core.connectors.sdk.source import ConnectorSource, make_source
from umbod.core.connectors.sdk.validation import json_snapshot
from umbod.core.persistence import Database, InsertCommand, TransactionMode

pytestmark = pytest.mark.asyncio
_AUTHOR = AdministratorDraftAuthor(DraftAuthor("issuer", "administrator"))
_INSPECTOR = AdministratorDraftAuthor(DraftAuthor("issuer", "different-administrator"))
_BASELINE = "private baseline implémentation"
_CANDIDATE = "private candidate implementation"
_SAVED_VALUE = "private saved workspace"
_UNSAVED = UnsavedConfiguration.NOT_SAVED
_CHECKS = ValidationChecks("passed", "passed", "passed", "not_checked")


class _Validator:
    def __init__(self, by_source: dict[ConnectorSource, ValidationOutcome | DraftValidationUnavailable]) -> None:
        self.profile_id = "current-profile"
        self.sources: list[ConnectorSource] = []
        self._by_source = by_source

    async def validate(self, source: ConnectorSource) -> ValidationOutcome:
        self.sources.append(source)
        result = self._by_source[source]
        if isinstance(result, DraftValidationUnavailable):
            raise result
        return result


class _DriftingValidator(_Validator):
    async def validate(self, source: ConnectorSource) -> ValidationOutcome:
        result = await super().validate(source)
        if source == _CANDIDATE:
            self.profile_id = "different-profile"
        return result


class _BusyValidator(_Validator):
    def __init__(self) -> None:
        super().__init__({_BASELINE: _valid(_manifest())})
        self.entered = Event()
        self.release = Event()

    async def validate(self, source: ConnectorSource) -> ValidationOutcome:
        self.entered.set()
        await self.release.wait()
        return await super().validate(source)


class _FaultyDraftStore(DatabaseDraftStore):
    def __init__(self, database: Database, fault: str) -> None:
        super().__init__(database)
        self._fault = fault

    async def read(self, author: AdministratorDraftAuthor, draft_id: UUID, revision_id: UUID) -> DraftRevision:
        revision = await super().read(author, draft_id, revision_id)
        if revision.source != _CANDIDATE:
            return revision
        match self._fault:
            case "draft_key":
                return replace(revision, receipt=replace(revision.receipt, draft_id=uuid4()))
            case "revision_key":
                return replace(revision, receipt=replace(revision.receipt, revision_id=uuid4()))
            case "digest":
                return replace(revision, source=f"{revision.source} changed")
            case "non_utf8":
                return replace(revision, source="\ud800")
            case _:
                raise DraftReadUnavailable(_CANDIDATE)


@pytest_asyncio.fixture
async def database() -> AsyncIterator[Database]:
    runtime = await prepared_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@pytest.fixture
def drafts(database: Database) -> SdkConnectorDrafts:
    return SdkConnectorDrafts(DatabaseDraftStore(database))


def _tool(
    name: str, description: str, input_schema: dict[str, JsonValue], output_schema: dict[str, JsonValue] | None,
) -> ValidatedToolSnapshot:
    output = (
        AbsentOutputSchema(state="absent") if output_schema is None else DeclaredOutputSchema(state="declared", json_schema=output_schema)
    )
    return ValidatedToolSnapshot(
        operation_name=name, handler_id=f"tool:{name}", upload="", description=description,
        input_schema=input_schema, output_schema=output,
    )


def _config(properties: dict[str, JsonValue], required: list[str]) -> str:
    return json_snapshot({"type": "object", "properties": properties, "required": required, "additionalProperties": False})


def _manifest() -> ValidatedManifestSnapshot:
    return ValidatedManifestSnapshot(
        manifest_version=2, configuration_check_handler_id="configuration_check",
        http_targets={},
        connector_id="sdk",
        display_name="SDK",
        description="Connector",
        capability_description="Read SDK data",
        configuration_schema_json=_config({}, []),
        tools=(_tool("operation", "Read", {}, None),),
    )


def _valid(manifest: ValidatedManifestSnapshot) -> ValidatedSource:
    return ValidatedSource("valid", _CHECKS, (), False, manifest)


async def _revisions(drafts: SdkConnectorDrafts, candidate_source: str) -> tuple[DraftReceipt, DraftReceipt]:
    baseline = await drafts.create(_AUTHOR, _BASELINE)
    candidate = await drafts.save_revision(_AUTHOR, baseline.draft_id, baseline.revision_id, candidate_source)
    assert isinstance(candidate, DraftReceipt)
    return baseline, candidate


def _inspection(drafts: SdkConnectorDrafts, validator: _Validator) -> SdkRevisionInspection:
    return SdkRevisionInspection(drafts, SdkDraftValidation(drafts, validator, 1))


async def _compare(
    drafts: SdkConnectorDrafts,
    before: ValidatedManifestSnapshot,
    after: ValidatedManifestSnapshot,
    saved: SavedConfiguration | UnsavedConfiguration,
) -> RevisionInspectionReport:
    baseline, candidate = await _revisions(drafts, _CANDIDATE)
    inspector = _inspection(drafts, _Validator({_BASELINE: _valid(before), _CANDIDATE: _valid(after)}))
    report = await inspector.inspect(_INSPECTOR, baseline.draft_id, baseline.revision_id, candidate.revision_id, saved)
    assert isinstance(report, RevisionInspectionReport)
    return report


async def test_inspection_distinguishes_an_asset_only_change_with_identical_manifests(
    drafts: SdkConnectorDrafts,
) -> None:
    first = make_source(_BASELINE, {"message.txt": "original"})
    second = make_source(_BASELINE, {"message.txt": "edited"})
    baseline = await drafts.create(_AUTHOR, first)
    candidate = await drafts.save_revision(_AUTHOR, baseline.draft_id, baseline.revision_id, second)
    assert isinstance(candidate, DraftReceipt)
    validator = _Validator({first: _valid(_manifest()), second: _valid(_manifest())})
    result = await _inspection(drafts, validator).inspect(
        _INSPECTOR, baseline.draft_id, baseline.revision_id, candidate.revision_id, _UNSAVED,
    )
    assert isinstance(result, RevisionInspectionReport)
    assert validator.sources == [first, second]
    assert result.baseline.revision.source_sha256 != result.candidate.revision.source_sha256


async def test_inspection_validates_two_exact_non_head_revisions_without_recording_summaries(
    drafts: SdkConnectorDrafts, monkeypatch: pytest.MonkeyPatch,
) -> None:
    baseline, candidate = await _revisions(drafts, _CANDIDATE)
    head = await drafts.save_revision(_AUTHOR, baseline.draft_id, candidate.revision_id, "not eligible for validation")
    assert isinstance(head, DraftReceipt)
    await drafts.record_validation(_AUTHOR, head, DraftValidationSummary("invalid", "old-profile"))
    before = await drafts.read_draft(_AUTHOR, head.draft_id)

    async def unexpected_write(*args: object) -> None:
        pytest.fail("Inspection must not record validation summaries")

    monkeypatch.setattr(drafts, "record_validation", unexpected_write)
    validator = _Validator({_BASELINE: _valid(_manifest()), _CANDIDATE: _valid(_manifest())})

    result = await _inspection(drafts, validator).inspect(
        _INSPECTOR, head.draft_id, baseline.revision_id, candidate.revision_id, SavedConfiguration({"workspace": _SAVED_VALUE}),
    )

    assert isinstance(result, RevisionInspectionReport)
    assert result.baseline.revision == baseline
    assert result.candidate.revision == candidate
    assert baseline.source_sha256 == sha256(_BASELINE.encode()).hexdigest()
    assert candidate.source_sha256 == sha256(_CANDIDATE.encode()).hexdigest()
    assert result.profile_id == "current-profile"
    assert validator.sources == [_BASELINE, _CANDIDATE]
    assert await drafts.read_draft(_AUTHOR, head.draft_id) == before
    assert all(secret not in repr(result) for secret in (_BASELINE, _CANDIDATE, _SAVED_VALUE))


@pytest.mark.parametrize("side", ["baseline", "candidate"])
async def test_inspection_compares_mixed_evidence_on_either_side(
    drafts: SdkConnectorDrafts, prompt: ValidatedPromptSnapshot, side: Literal["baseline", "candidate"],
) -> None:
    baseline, candidate = await _revisions(drafts, _CANDIDATE)
    mixed = _manifest().model_copy(update={"manifest_version": 3, "prompts": (prompt,)})
    outcomes = {_BASELINE: _valid(_manifest()), _CANDIDATE: _valid(_manifest())}
    outcomes[_BASELINE if side == "baseline" else _CANDIDATE] = _valid(mixed)

    result = await _inspection(drafts, _Validator(outcomes)).inspect(
        _INSPECTOR, baseline.draft_id, baseline.revision_id, candidate.revision_id, _UNSAVED,
    )

    assert isinstance(result, RevisionInspectionReport)
    if side == "baseline":
        assert (result.baseline.manifest_version, result.candidate.manifest_version) == (3, 2)
        assert result.comparison.prompts.removed == (prompt,)
        assert result.comparison.blockers == ("operation_set_changed",)
    else:
        assert (result.baseline.manifest_version, result.candidate.manifest_version) == (2, 3)
        assert result.comparison.prompts.added == (prompt,)
        assert result.comparison.no_static_blockers


@pytest.mark.parametrize("schema", ["{", "[]", '{"default": NaN}'])
async def test_inspection_rejects_malformed_configuration_evidence(drafts: SdkConnectorDrafts, schema: str) -> None:
    baseline, candidate = await _revisions(drafts, _CANDIDATE)
    invalid = _manifest().model_copy(update={"configuration_schema_json": schema})
    validator = _Validator({_BASELINE: _valid(_manifest()), _CANDIDATE: _valid(invalid)})

    result = await _inspection(drafts, validator).inspect(
        _INSPECTOR, baseline.draft_id, baseline.revision_id, candidate.revision_id, _UNSAVED,
    )

    assert result == RevisionInspectionFailure("candidate", "incomplete_evidence")


@pytest.mark.parametrize("same_revision", [True, False])
async def test_identical_source_still_binds_both_requested_revision_ids(drafts: SdkConnectorDrafts, same_revision: bool) -> None:
    first, second = await _revisions(drafts, _BASELINE)
    candidate = first if same_revision else second
    inspector = _inspection(drafts, _Validator({_BASELINE: _valid(_manifest())}))

    result = await inspector.inspect(_INSPECTOR, first.draft_id, first.revision_id, candidate.revision_id, _UNSAVED)

    assert isinstance(result, RevisionInspectionReport)
    assert result.baseline.revision == first
    assert result.candidate.revision == candidate
    assert result.comparison.no_static_blockers


@pytest.mark.parametrize("foreign_revision", [True, False])
async def test_unavailable_exact_revision_never_starts_validation(drafts: SdkConnectorDrafts, foreign_revision: bool) -> None:
    first = await drafts.create(_AUTHOR, _BASELINE)
    foreign = await drafts.create(_AUTHOR, _CANDIDATE)
    validator = _Validator({})

    result = await _inspection(drafts, validator).inspect(
        _INSPECTOR, first.draft_id, first.revision_id, foreign.revision_id if foreign_revision else uuid4(), _UNSAVED,
    )

    assert result == RevisionInspectionFailure("candidate", "revision_not_found")
    assert not validator.sources


async def test_private_legacy_revision_is_not_available_for_inspection(database: Database, drafts: SdkConnectorDrafts) -> None:
    draft_id, revision_id = uuid4(), uuid4()
    row = DraftRow(draft_id=str(draft_id), issuer=_AUTHOR.author.issuer, subject=_AUTHOR.author.subject, head_revision_id=str(revision_id))
    revision = RevisionRow(draft_id=str(draft_id), revision_id=str(revision_id), source=_BASELINE, source_sha256=sha256(_BASELINE.encode()).hexdigest())
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(DRAFT_TABLE, InsertCommand(row=row))
        await session.insert(REVISION_TABLE, InsertCommand(row=revision))
    validator = _Validator({})

    result = await _inspection(drafts, validator).inspect(_AUTHOR, draft_id, revision_id, revision_id, _UNSAVED)

    assert result == RevisionInspectionFailure("baseline", "revision_not_found")
    assert not validator.sources


@pytest.mark.parametrize(
    ("fault", "expected"),
    [("draft_key", "revision_key_mismatch"), ("revision_key", "revision_key_mismatch"), ("digest", "source_digest_mismatch"),
     ("non_utf8", "source_invalid"), ("unavailable", "revision_read_unavailable")],
)
async def test_corrupt_or_unavailable_read_fails_before_validation(database: Database, fault: str, expected: str) -> None:
    drafts = SdkConnectorDrafts(_FaultyDraftStore(database, fault))
    first, second = await _revisions(drafts, _CANDIDATE)
    validator = _Validator({})

    result = await _inspection(drafts, validator).inspect(_INSPECTOR, first.draft_id, first.revision_id, second.revision_id, _UNSAVED)

    assert isinstance(result, RevisionInspectionFailure)
    assert (result.side, result.code) == ("candidate", expected)
    assert _CANDIDATE not in repr(result)
    assert not validator.sources


@pytest.mark.parametrize(
    ("status", "expected"),
    [("invalid", "validation_invalid"), ("inconclusive", "validation_inconclusive"), ("valid", "incomplete_evidence")],
)
async def test_non_evidence_outcomes_never_produce_comparison(
    drafts: SdkConnectorDrafts, status: Literal["valid", "invalid", "inconclusive"], expected: str,
) -> None:
    first, second = await _revisions(drafts, _CANDIDATE)
    diagnostic = DraftDiagnostic("fake", "load", "error", _CANDIDATE, _SAVED_VALUE, ())
    validator = _Validator({_BASELINE: _valid(_manifest()), _CANDIDATE: ValidationOutcome(status, _CHECKS, (diagnostic,), False)})

    result = await _inspection(drafts, validator).inspect(_INSPECTOR, first.draft_id, first.revision_id, second.revision_id, _UNSAVED)

    assert isinstance(result, RevisionInspectionFailure)
    assert (result.side, result.code) == ("candidate", expected)
    assert all(secret not in repr(result) for secret in (_CANDIDATE, _SAVED_VALUE))


@pytest.mark.parametrize("profile_drift", [True, False])
async def test_validation_service_failure_or_profile_drift_never_produces_comparison(
    drafts: SdkConnectorDrafts, profile_drift: bool,
) -> None:
    first, second = await _revisions(drafts, _CANDIDATE)
    before = _valid(_manifest())
    if profile_drift:
        validator = _DriftingValidator({_BASELINE: before, _CANDIDATE: before})
    else:
        validator = _Validator({_BASELINE: before, _CANDIDATE: DraftValidationUnavailable(_CANDIDATE)})

    result = await _inspection(drafts, validator).inspect(_INSPECTOR, first.draft_id, first.revision_id, second.revision_id, _UNSAVED)

    assert result == RevisionInspectionFailure("candidate", "validation_profile_mismatch" if profile_drift else "validation_unavailable")
    assert _CANDIDATE not in repr(result)


async def test_busy_validator_does_not_queue_inspection(drafts: SdkConnectorDrafts) -> None:
    first, second = await _revisions(drafts, _CANDIDATE)
    validator = _BusyValidator()
    validation = SdkDraftValidation(drafts, validator, 1)
    busy = create_task(validation.validate_saved_revision(DraftRevision(first, _BASELINE)))
    try:
        await wait_for(validator.entered.wait(), timeout=2)
        result = await SdkRevisionInspection(drafts, validation).inspect(
            _INSPECTOR, first.draft_id, first.revision_id, second.revision_id, _UNSAVED,
        )
    finally:
        validator.release.set()
        await busy

    assert result == RevisionInspectionFailure("baseline", "validation_unavailable")


async def test_tool_contract_changes_are_reported_without_blocking(drafts: SdkConnectorDrafts) -> None:
    before = _manifest()
    tool = _tool("operation", "List", {"type": "object"}, {})
    after = before.model_copy(update={"tools": (tool,)})

    result = (await _compare(drafts, before, after, _UNSAVED)).comparison

    change, = result.tools.changed
    assert change.fields == ("description", "input_schema", "output_schema")
    assert change.before.output_schema == AbsentOutputSchema(state="absent")
    assert change.after == tool
    assert result.tools.client_compatibility_risk
    assert result.no_static_blockers
    assert not result.prompts.client_compatibility_risk and not result.resources.client_compatibility_risk
    assert result.runtime_checks == "not_run"


async def test_schema_comparison_distinguishes_json_types_and_output_removal(drafts: SdkConnectorDrafts) -> None:
    before = _manifest().model_copy(update={"tools": (
        _tool("z", "Z", {}, {}), _tool("a", "A", {"const": True}, None), _tool("m", "M", {"enum": ["x", "y"]}, None),
    )})
    after = before.model_copy(update={"tools": (
        _tool("m", "M", {"enum": ["y", "x"]}, None), _tool("z", "Z", {}, None), _tool("a", "A", {"const": 1}, None),
    )})

    result = (await _compare(drafts, before, after, _UNSAVED)).comparison

    assert tuple((change.before.operation_name, change.fields) for change in result.tools.changed) == (
        ("a", ("input_schema",)), ("m", ("input_schema",)), ("z", ("output_schema",)),
    )
    assert result.tools.changed[-1].before.output_schema == DeclaredOutputSchema(state="declared", json_schema={})
    assert result.tools.changed[-1].after.output_schema == AbsentOutputSchema(state="absent")
    assert result.no_static_blockers


async def test_source_object_key_and_tool_order_changes_do_not_change_capabilities(drafts: SdkConnectorDrafts) -> None:
    left = _tool("a", "Read", {"type": "object", "title": "Item", "properties": {}}, {"type": "string", "minLength": 1})
    same = _tool("a", "Read", {"properties": {}, "title": "Item", "type": "object"}, {"minLength": 1, "type": "string"})
    other = _tool("z", "List", {}, None)
    before = _manifest().model_copy(update={"tools": (other, left)})
    after = before.model_copy(update={"tools": (same, other)})

    result = (await _compare(drafts, before, after, _UNSAVED)).comparison

    assert not result.tools.client_compatibility_risk
    assert result.no_static_blockers
    assert result.runtime_checks == "not_run"


async def test_revision_allows_recursive_tool_inputs_but_not_recursive_outputs(drafts: SdkConnectorDrafts) -> None:
    task = _tool("operation", "Read", task_schema(), None)
    baseline = _manifest().model_copy(update={"tools": (task,)})
    candidate = baseline.model_copy(update={"tools": (_tool("operation", "Read", task_schema(), task_schema()),)})

    comparison = (await _compare(drafts, baseline, candidate, _UNSAVED)).comparison

    assert comparison.tools.changed[0].fields == ("output_schema",)
    assert comparison.blockers == ("unsupported_candidate_manifest", ToolPolicyBlocker("operation", "unsupported_output_schema"))


async def test_renames_and_unsupported_candidate_schemas_report_all_blockers(drafts: SdkConnectorDrafts) -> None:
    before = _manifest().model_copy(update={"tools": (_tool("z", "Z", {}, None), _tool("a", "A", {}, None))})
    after = before.model_copy(update={"tools": (
        _tool("z.new", "Z", {"pattern": "^a"}, {"pattern": "^b"}), _tool("a_new", "A", {}, None),
    )})

    result = (await _compare(drafts, before, after, _UNSAVED)).comparison

    assert [tool.operation_name for tool in result.tools.removed] == ["a", "z"]
    assert [tool.operation_name for tool in result.tools.added] == ["a_new", "z.new"]
    assert result.blockers == (
        "operation_set_changed", "unsupported_candidate_manifest", ToolPolicyBlocker("z.new", "unsupported_operation_name"),
        ToolPolicyBlocker("z.new", "unsupported_input_schema"), ToolPolicyBlocker("z.new", "unsupported_output_schema"),
    )
    assert not result.no_static_blockers


async def test_changed_identity_and_unsupported_metadata_are_blockers(drafts: SdkConnectorDrafts) -> None:
    before = _manifest()
    after = before.model_copy(update={"connector_id": "other", "http_targets": {"tracker": ""}})

    result = await _compare(drafts, before, after, _UNSAVED)

    assert (result.baseline.declared_connector_id, result.candidate.declared_connector_id) == ("sdk", "other")
    assert (result.baseline.manifest_version, result.candidate.manifest_version) == (2, 2)
    assert result.comparison.blockers == ("connector_identity_changed", "unsupported_candidate_manifest")


async def test_managed_normalization_avoids_reporting_implicit_length_bound_as_change(drafts: SdkConnectorDrafts) -> None:
    before = _manifest().model_copy(update={"configuration_schema_json": _config({"workspace": {"type": "string"}}, [])})
    after = before.model_copy(update={"configuration_schema_json": _config({"workspace": {"type": "string", "maxLength": 1024}}, [])})

    result = (await _compare(drafts, before, after, _UNSAVED)).comparison

    assert result.configuration == ConfigurationComparison(UnchangedConfigurationSchema(), "not_required")
    assert result.no_static_blockers


@pytest.mark.parametrize("saved", [SavedConfiguration({}), SavedConfiguration({"workspace": _SAVED_VALUE}), _UNSAVED])
async def test_optional_configuration_addition_and_annotation_change_keep_saved_values_without_defaults(
    drafts: SdkConnectorDrafts, saved: SavedConfiguration | UnsavedConfiguration,
) -> None:
    before = _manifest().model_copy(update={"configuration_schema_json": _config({"workspace": {"type": "string"}}, [])})
    after = before.model_copy(update={"configuration_schema_json": _config({
        "workspace": {"type": "string", "title": "Workspace label"}, "region": {"type": "string"},
    }, [])})
    original = dict(saved.values) if isinstance(saved, SavedConfiguration) else {}

    result = (await _compare(drafts, before, after, saved)).comparison

    change = result.configuration.schema_change
    assert isinstance(change, ConfigurationSchemaChange)
    assert change.representation == "managed_normalized"
    assert "Workspace label" in change.after_json and "Workspace label" not in change.before_json
    if isinstance(saved, SavedConfiguration):
        assert result.configuration.saved_configuration == "retained"
        assert result.no_static_blockers
        assert saved.values == original
    else:
        assert result.configuration.saved_configuration == "unsaved"
        assert result.blockers == ("unsaved_configuration",)
    assert _SAVED_VALUE not in repr(result)


@pytest.mark.parametrize(
    ("properties", "required"),
    [({"workspace": {"type": "string"}, "region": {"type": "string"}}, ["region"]),
     ({}, []), ({"workspace": {"type": "string", "enum": ["candidate-choice"]}}, [])],
)
async def test_configuration_migration_is_rejected_without_echoing_saved_values(
    drafts: SdkConnectorDrafts, properties: dict[str, JsonValue], required: list[str],
) -> None:
    before = _manifest().model_copy(update={"configuration_schema_json": _config({"workspace": {"type": "string"}}, [])})
    after = before.model_copy(update={"configuration_schema_json": _config(properties, required)})
    saved = SavedConfiguration({"workspace": _SAVED_VALUE})

    result = (await _compare(drafts, before, after, saved)).comparison

    assert result.blockers == ("saved_configuration_rejected",)
    assert result.configuration.saved_configuration == "rejected"
    assert _SAVED_VALUE not in repr(result)
    assert saved.values == {"workspace": _SAVED_VALUE}


@pytest.mark.parametrize("candidate_unsupported", [True, False])
async def test_raw_configuration_changes_survive_unavailable_normalization(
    drafts: SdkConnectorDrafts, candidate_unsupported: bool,
) -> None:
    supported = _manifest()
    raw = _config({"workspace": {"type": "string", "pattern": "^workspace"}}, [])
    unsupported = supported.model_copy(update={"configuration_schema_json": raw})
    before, after = (supported, unsupported) if candidate_unsupported else (unsupported, supported)

    result = (await _compare(drafts, before, after, SavedConfiguration({}))).comparison

    assert result.configuration.schema_change == ConfigurationSchemaChange(
        before.configuration_schema_json, after.configuration_schema_json, "raw_validated",
    )
    assert result.blockers == (
        ("unsupported_candidate_configuration_schema", "unsupported_candidate_runtime_configuration_schema")
        if candidate_unsupported else ("unsupported_baseline_configuration_schema",)
    )


async def test_submission_projection_preserves_the_reviewed_contract(
    database: Database, drafts: SdkConnectorDrafts,
) -> None:
    source_tool = _tool("operation", "Read", {"type": "object"}, {"type": "array"})
    manifest = _manifest().model_copy(update={"tools": (source_tool,)})
    revision = await drafts.create(_AUTHOR, _BASELINE)
    validation = SdkDraftValidation(drafts, _Validator({_BASELINE: _valid(manifest)}), 1)
    submitter = SdkConnectorSubmit(drafts, lambda: validation, DatabaseManagedConnectorStore(database))
    catalog = DatabaseManagedConnectorCatalogStore(database)

    submitted = await submitter.submit(_AUTHOR, revision.draft_id, revision.revision_id)
    assert isinstance(submitted, ManagedConnectorReceipt)
    inventory = await catalog.read_inventory(submitted.connector_id)

    assert isinstance(inventory, ManagedInventoryAvailable)
    assert inventory.capabilities.tools == (source_tool,)
