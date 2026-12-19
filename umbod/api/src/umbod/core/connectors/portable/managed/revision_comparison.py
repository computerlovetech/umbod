from dataclasses import dataclass
from json import loads
from typing import Literal

from ..draft_validation.models import DeclaredOutputSchema, ValidatedManifestSnapshot, ValidatedToolSnapshot
from ..validation import json_snapshot
from .catalog import check_configuration
from .catalog_models import SavedConfiguration, UnsavedConfiguration
from .configuration_schema import (
    UnsupportedManagedConfiguration,
    UnsupportedManagedManifest,
    check_managed_manifest_metadata,
    normalize_configuration_schema,
    pinned_configuration_fields,
)
from .runtime_schema import portable_runtime_schema_supported
from .tool_names import portable_tool_is_addressable


type ToolContractField = Literal["description", "input_schema", "output_schema"]
type ContractBlocker = Literal[
    "connector_identity_changed", "operation_set_changed", "unsupported_candidate_manifest", "no_candidate_tools",
    "unsupported_baseline_configuration_schema", "unsupported_candidate_configuration_schema",
    "unsupported_candidate_runtime_configuration_schema", "unsaved_configuration", "saved_configuration_rejected",
]
type ToolBlockerCode = Literal["unsupported_operation_name", "unsupported_input_schema", "unsupported_output_schema"]
type ConfigurationRetention = Literal["not_required", "retained", "unsaved", "rejected", "not_checkable"]


@dataclass(frozen=True, slots=True)
class ToolContractChange:
    before: ValidatedToolSnapshot
    after: ValidatedToolSnapshot
    fields: tuple[ToolContractField, ...]


@dataclass(frozen=True, slots=True)
class ToolContractComparison:
    added: tuple[ValidatedToolSnapshot, ...]
    removed: tuple[ValidatedToolSnapshot, ...]
    changed: tuple[ToolContractChange, ...]

    @property
    def client_compatibility_risk(self) -> bool:
        return bool(self.added or self.removed or self.changed)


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
    tools: ToolContractComparison
    configuration: ConfigurationComparison
    blockers: tuple[ContractBlocker | ToolPolicyBlocker, ...]
    prompts: Literal["unsupported"]
    resources: Literal["unsupported"]
    runtime_checks: Literal["not_run"]

    @property
    def no_static_blockers(self) -> bool:
        return not self.blockers


def compare_revision_contracts(
    baseline: ValidatedManifestSnapshot,
    candidate: ValidatedManifestSnapshot,
    saved_configuration: SavedConfiguration | UnsavedConfiguration,
) -> RevisionContractComparison:
    tools = _compare_tools(baseline.tools, candidate.tools)
    configuration, configuration_blockers = _compare_configuration(baseline, candidate, saved_configuration)
    return RevisionContractComparison(
        tools, configuration,
        (*_manifest_blockers(baseline, candidate, tools), *configuration_blockers, *_tool_blockers(candidate.tools)),
        "unsupported", "unsupported", "not_run",
    )


def _compare_tools(
    baseline: tuple[ValidatedToolSnapshot, ...], candidate: tuple[ValidatedToolSnapshot, ...],
) -> ToolContractComparison:
    before = {tool.operation_name: tool for tool in baseline}
    after = {tool.operation_name: tool for tool in candidate}
    changed: list[ToolContractChange] = []
    for name in sorted(before.keys() & after.keys()):
        fields = _changed_fields(before[name], after[name])
        if fields:
            changed.append(ToolContractChange(before[name], after[name], fields))
    return ToolContractComparison(
        added=tuple(after[name] for name in sorted(after.keys() - before.keys())),
        removed=tuple(before[name] for name in sorted(before.keys() - after.keys())),
        changed=tuple(changed),
    )


def _changed_fields(before: ValidatedToolSnapshot, after: ValidatedToolSnapshot) -> tuple[ToolContractField, ...]:
    fields: tuple[ToolContractField, ...] = ("description", "input_schema", "output_schema")
    before_fields, after_fields = before.model_dump(), after.model_dump()
    return tuple(field for field in fields if json_snapshot(before_fields[field]) != json_snapshot(after_fields[field]))


def _manifest_blockers(
    baseline: ValidatedManifestSnapshot, candidate: ValidatedManifestSnapshot, tools: ToolContractComparison,
) -> list[ContractBlocker]:
    blockers: list[ContractBlocker] = []
    if baseline.connector_id != candidate.connector_id:
        blockers.append("connector_identity_changed")
    if tools.removed:
        blockers.append("operation_set_changed")
    try:
        check_managed_manifest_metadata(candidate)
    except UnsupportedManagedManifest:
        blockers.append("unsupported_candidate_manifest")
    if not candidate.tools:
        blockers.append("no_candidate_tools")
    return blockers


def _tool_blockers(tools: tuple[ValidatedToolSnapshot, ...]) -> list[ToolPolicyBlocker]:
    blockers: list[ToolPolicyBlocker] = []
    for tool in sorted(tools, key=lambda tool: tool.operation_name):
        name = tool.operation_name
        if not portable_tool_is_addressable(name):
            blockers.append(ToolPolicyBlocker(name, "unsupported_operation_name"))
        if not portable_runtime_schema_supported(tool.input_schema):
            blockers.append(ToolPolicyBlocker(name, "unsupported_input_schema"))
        if isinstance(tool.output_schema, DeclaredOutputSchema) and not portable_runtime_schema_supported(tool.output_schema.json_schema):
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
    if not portable_runtime_schema_supported(after_raw):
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
    return isinstance(checked, SavedConfiguration) and checked.values == saved.values
