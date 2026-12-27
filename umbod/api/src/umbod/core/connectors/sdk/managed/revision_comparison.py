from collections.abc import Callable
from dataclasses import dataclass
from json import loads
from typing import Literal

from umbod_sdk.connectors.api.schema_policy import base_schema_supported

from ..draft_validation.models import (
    DeclaredOutputSchema, ValidatedManifestSnapshot, ValidatedPromptSnapshot, ValidatedResourceSnapshot, ValidatedToolSnapshot,
)
from ..validation import json_snapshot
from .catalog import check_configuration
from .catalog_models import SavedConfiguration, UnsavedConfiguration
from .configuration_schema import (
    UnsupportedManagedConfiguration,
    UnsupportedManagedManifest,
    check_managed_manifest_metadata,
    normalize_configuration_schema,
    pinned_configuration_fields,
    supports_managed_manifest,
)
from .runtime_schema import capability_input_supported
from .tool_names import sdk_tool_is_addressable


type ToolContractField = Literal["description", "input_schema", "output_schema", "upload"]
type PromptContractField = Literal["description", "input_schema", "handler_id"]
type ResourceContractField = Literal["name", "description", "input_schema", "handler_id"]
type ContractBlocker = Literal[
    "connector_identity_changed", "operation_set_changed", "unsupported_candidate_manifest",
    "unsupported_baseline_configuration_schema", "unsupported_candidate_configuration_schema",
    "unsupported_candidate_runtime_configuration_schema", "unsaved_configuration", "saved_configuration_rejected",
]
type ToolBlockerCode = Literal["unsupported_operation_name", "unsupported_input_schema", "unsupported_output_schema"]
type ConfigurationRetention = Literal["not_required", "retained", "unsaved", "rejected", "not_checkable"]


@dataclass(frozen=True, slots=True)
class ContractChange[Declaration, Field]:
    before: Declaration
    after: Declaration
    fields: tuple[Field, ...]


@dataclass(frozen=True, slots=True)
class ContractComparison[Declaration, Field]:
    added: tuple[Declaration, ...]
    removed: tuple[Declaration, ...]
    changed: tuple[ContractChange[Declaration, Field], ...]

    @property
    def client_compatibility_risk(self) -> bool:
        return bool(self.added or self.removed or self.changed)


@dataclass(frozen=True, slots=True)
class ConnectionTestComparison:
    before: str
    after: str


type ToolContractChange = ContractChange[ValidatedToolSnapshot, ToolContractField]
type PromptComparison = ContractComparison[ValidatedPromptSnapshot, PromptContractField]
type ResourceComparison = ContractComparison[ValidatedResourceSnapshot, ResourceContractField]


@dataclass(frozen=True, slots=True)
class UnchangedConfigurationSchema:
    pass


@dataclass(frozen=True, slots=True)
class ConfigurationSchemaChange:
    before_json: str
    after_json: str
    representation: Literal["managed_normalized", "raw_validated"]


@dataclass(frozen=True, slots=True)
class ConfigurationComparison:
    schema_change: ConfigurationSchemaChange | UnchangedConfigurationSchema
    saved_configuration: ConfigurationRetention


@dataclass(frozen=True, slots=True)
class ToolPolicyBlocker:
    operation_name: str
    code: ToolBlockerCode


@dataclass(frozen=True, slots=True)
class RevisionContractComparison:
    tools: ContractComparison[ValidatedToolSnapshot, ToolContractField]
    configuration: ConfigurationComparison
    blockers: tuple[ContractBlocker | ToolPolicyBlocker, ...]
    prompts: PromptComparison
    resources: ResourceComparison
    connection_test: ConnectionTestComparison
    runtime_checks: Literal["not_run"]

    @property
    def no_static_blockers(self) -> bool:
        return not self.blockers


def compare_revision_contracts(
    baseline: ValidatedManifestSnapshot,
    candidate: ValidatedManifestSnapshot,
    saved_configuration: SavedConfiguration | UnsavedConfiguration,
) -> RevisionContractComparison:
    if not supports_managed_manifest(baseline):
        raise UnsupportedManagedManifest()
    tools: ContractComparison[ValidatedToolSnapshot, ToolContractField] = _compare(
        baseline.tools, candidate.tools, lambda tool: tool.operation_name,
        ("description", "input_schema", "output_schema", "upload"),
    )
    prompts: PromptComparison = _compare(
        baseline.prompts, candidate.prompts, lambda prompt: prompt.name,
        ("description", "input_schema", "handler_id"),
    )
    resources: ResourceComparison = _compare(
        baseline.resources, candidate.resources, lambda resource: resource.uri_template,
        ("name", "description", "input_schema", "handler_id"),
    )
    removed = bool(tools.removed or prompts.removed or resources.removed)
    configuration, configuration_blockers = _compare_configuration(baseline, candidate, saved_configuration)
    manifest_blockers = _manifest_blockers(baseline, candidate, removed)
    tool_blockers = _tool_blockers(candidate.tools) if "unsupported_candidate_manifest" in manifest_blockers else []
    return RevisionContractComparison(
        tools, configuration,
        (*manifest_blockers, *configuration_blockers, *tool_blockers),
        prompts, resources, ConnectionTestComparison(baseline.connection_test, candidate.connection_test), "not_run",
    )


def _compare[Declaration: ValidatedToolSnapshot | ValidatedPromptSnapshot, Field: str](
    baseline: tuple[Declaration, ...], candidate: tuple[Declaration, ...], key: Callable[[Declaration], str],
    fields: tuple[Field, ...],
) -> ContractComparison[Declaration, Field]:
    before = {key(item): item for item in baseline}
    after = {key(item): item for item in candidate}
    changed: list[ContractChange[Declaration, Field]] = []
    for name in sorted(before.keys() & after.keys()):
        previous, current = before[name].model_dump(), after[name].model_dump()
        differences = tuple(field for field in fields if json_snapshot(previous[field]) != json_snapshot(current[field]))
        if differences:
            changed.append(ContractChange(before[name], after[name], differences))
    return ContractComparison(
        added=tuple(after[name] for name in sorted(after.keys() - before.keys())),
        removed=tuple(before[name] for name in sorted(before.keys() - after.keys())),
        changed=tuple(changed),
    )


def _manifest_blockers(
    baseline: ValidatedManifestSnapshot, candidate: ValidatedManifestSnapshot, removed: bool,
) -> list[ContractBlocker]:
    blockers: list[ContractBlocker] = []
    if baseline.connector_id != candidate.connector_id:
        blockers.append("connector_identity_changed")
    if removed:
        blockers.append("operation_set_changed")
    try:
        check_managed_manifest_metadata(candidate)
    except UnsupportedManagedManifest:
        blockers.append("unsupported_candidate_manifest")
    return blockers


def _tool_blockers(tools: tuple[ValidatedToolSnapshot, ...]) -> list[ToolPolicyBlocker]:
    blockers: list[ToolPolicyBlocker] = []
    for tool in sorted(tools, key=lambda tool: tool.operation_name):
        name = tool.operation_name
        if not sdk_tool_is_addressable(name):
            blockers.append(ToolPolicyBlocker(name, "unsupported_operation_name"))
        if not capability_input_supported(tool):
            blockers.append(ToolPolicyBlocker(name, "unsupported_input_schema"))
        if isinstance(tool.output_schema, DeclaredOutputSchema) and not base_schema_supported(tool.output_schema.json_schema):
            blockers.append(ToolPolicyBlocker(name, "unsupported_output_schema"))
    return blockers


@dataclass(frozen=True, slots=True)
class _UnsupportedSchema:
    pass


def _normalized_schema(raw: str) -> str | _UnsupportedSchema:
    try:
        return normalize_configuration_schema(raw)
    except UnsupportedManagedConfiguration:
        return _UnsupportedSchema()


def _compare_configuration(
    baseline: ValidatedManifestSnapshot,
    candidate: ValidatedManifestSnapshot,
    saved: SavedConfiguration | UnsavedConfiguration,
) -> tuple[ConfigurationComparison, list[ContractBlocker]]:
    before_raw = loads(baseline.configuration_schema_json)
    after_raw = loads(candidate.configuration_schema_json)
    before = _normalized_schema(baseline.configuration_schema_json)
    after = _normalized_schema(candidate.configuration_schema_json)
    change = _configuration_change(before, after, before_raw, after_raw)
    blockers: list[ContractBlocker] = []
    if isinstance(before, _UnsupportedSchema):
        blockers.append("unsupported_baseline_configuration_schema")
    if isinstance(after, _UnsupportedSchema):
        blockers.append("unsupported_candidate_configuration_schema")
    if not base_schema_supported(after_raw):
        blockers.append("unsupported_candidate_runtime_configuration_schema")
    retention, retention_blockers = _configuration_retention(change, after, saved)
    return ConfigurationComparison(change, retention), [*blockers, *retention_blockers]


def _configuration_change(
    before: str | _UnsupportedSchema, after: str | _UnsupportedSchema, before_raw: object, after_raw: object,
) -> ConfigurationSchemaChange | UnchangedConfigurationSchema:
    if isinstance(before, str) and isinstance(after, str):
        return ConfigurationSchemaChange(before, after, "managed_normalized") if before != after else UnchangedConfigurationSchema()
    raw_before, raw_after = json_snapshot(before_raw), json_snapshot(after_raw)
    if raw_before != raw_after:
        return ConfigurationSchemaChange(raw_before, raw_after, "raw_validated")
    return UnchangedConfigurationSchema()


def _configuration_retention(
    change: ConfigurationSchemaChange | UnchangedConfigurationSchema,
    schema: str | _UnsupportedSchema,
    saved: SavedConfiguration | UnsavedConfiguration,
) -> tuple[ConfigurationRetention, tuple[ContractBlocker, ...]]:
    if isinstance(change, UnchangedConfigurationSchema):
        return "not_required", ()
    if isinstance(saved, UnsavedConfiguration):
        return "unsaved", ("unsaved_configuration",)
    if isinstance(schema, _UnsupportedSchema):
        return "not_checkable", ()
    if retains_configuration(schema, saved):
        return "retained", ()
    return "rejected", ("saved_configuration_rejected",)


def retains_configuration(schema: str, saved: SavedConfiguration) -> bool:
    checked = check_configuration(pinned_configuration_fields(schema), saved.values)
    return isinstance(checked, SavedConfiguration) and json_snapshot(checked.values) == json_snapshot(saved.values)
