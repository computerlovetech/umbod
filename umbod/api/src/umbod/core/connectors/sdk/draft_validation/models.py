from dataclasses import dataclass, field
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, JsonValue, model_validator

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.proxies import Model

from ..contracts import SdkHttpTarget, SdkManifest
from ..validation import json_snapshot


type ValidationStatus = Literal["valid", "invalid", "inconclusive"]
type CheckStatus = Literal["passed", "failed", "not_checked", "warnings"]
type DiagnosticStage = Literal["load", "manifest", "handler_imports"]


@dataclass(frozen=True, slots=True)
class SourcePosition:
    line: int
    column: int


@dataclass(frozen=True, slots=True)
class DraftDiagnostic:
    code: str
    stage: DiagnosticStage
    severity: Literal["error", "warning"]
    message: str
    action: str
    positions: tuple[SourcePosition, ...]


@dataclass(frozen=True, slots=True)
class ValidationChecks:
    load: CheckStatus
    manifest: CheckStatus
    handler_imports: CheckStatus
    handler_execution: Literal["not_checked"]


@dataclass(frozen=True, slots=True)
class ValidationOutcome:
    status: ValidationStatus
    checks: ValidationChecks
    diagnostics: tuple[DraftDiagnostic, ...]
    diagnostics_truncated: bool


class AbsentOutputSchema(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    state: Literal["absent"]


class DeclaredOutputSchema(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    state: Literal["declared"]
    json_schema: dict[str, JsonValue]


class ValidatedToolSnapshot(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    operation_name: str
    description: str
    input_schema: dict[str, JsonValue]
    output_schema: Annotated[AbsentOutputSchema | DeclaredOutputSchema, Field(discriminator="state")]
    handler_id: str
    upload: str


class ValidatedPromptSnapshot(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    name: str
    description: str
    input_schema: dict[str, JsonValue]
    handler_id: str


class ValidatedResourceSnapshot(ValidatedPromptSnapshot):
    uri_template: str


class ValidatedManifestSnapshot(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    manifest_version: Literal[2, 3]
    connector_id: str
    display_name: str
    description: str
    configuration_check_handler_id: Literal["configuration_check"]
    configuration_schema_json: str = Field(repr=False)
    tools: tuple[ValidatedToolSnapshot, ...]
    http_targets: dict[str, str | SdkHttpTarget]
    http_operations: dict[str, dict[str, JsonValue]] = Field(default_factory=dict, repr=False)
    capability_description: CapabilityDescription
    prompts: tuple[ValidatedPromptSnapshot, ...] = ()
    resources: tuple[ValidatedResourceSnapshot, ...] = ()
    connection_test: str = ""

    @property
    def has_extended_features(self) -> bool:
        return bool(self.prompts or self.resources or self.connection_test or any(tool.upload for tool in self.tools))

    @model_validator(mode="after")
    def check_version(self) -> Self:
        if (self.manifest_version == 3) != self.has_extended_features:
            raise ValueError("manifest_version does not match declared features")
        return self


def validated_manifest_snapshot(manifest: SdkManifest) -> ValidatedManifestSnapshot:
    return ValidatedManifestSnapshot(
        manifest_version=manifest["manifest_version"],
        connector_id=manifest["connector_id"],
        display_name=manifest["display_name"],
        description=manifest["description"],
        http_targets=manifest["http_targets"],
        http_operations=manifest.get("http_operations", {}),
        capability_description=manifest["capability_description"],
        configuration_check_handler_id=manifest["configuration_check_handler_id"],
        configuration_schema_json=json_snapshot(manifest["configuration_schema"]),
        connection_test=manifest.get("connection_test", ""),
        prompts=tuple(ValidatedPromptSnapshot.model_validate(prompt) for prompt in manifest.get("prompts", [])),
        resources=tuple(ValidatedResourceSnapshot.model_validate(resource) for resource in manifest.get("resources", [])),
        tools=tuple(
            ValidatedToolSnapshot(
                operation_name=tool["operation_name"], description=tool["description"],
                input_schema=tool["input_schema"],
                handler_id=tool["handler_id"],
                upload=tool.get("upload", ""),
                output_schema=(
                    DeclaredOutputSchema(state="declared", json_schema=tool["output_schema"])
                    if "output_schema" in tool else AbsentOutputSchema(state="absent")
                ),
            )
            for tool in manifest["tools"]
        ),
    )


@dataclass(frozen=True, slots=True)
class ValidatedSource(ValidationOutcome):
    manifest: ValidatedManifestSnapshot = field(repr=False)


@dataclass(frozen=True, slots=True)
class DraftValidationReport:
    draft_id: UUID
    revision_id: UUID
    profile_id: str
    outcome: ValidationOutcome
