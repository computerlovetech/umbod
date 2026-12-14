from dataclasses import dataclass, field
from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, JsonValue

from umbod.core.capabilities.descriptions.domain import CapabilityDescription
from umbod.proxies import Model

from ..contracts import PortableHttpTarget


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


class PortableToolDescription(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    operation_name: str
    description: str
    input_schema: dict[str, JsonValue]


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


class ValidatedManifestSnapshot(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    manifest_version: Literal[2]
    connector_id: str
    display_name: str
    description: str
    configuration_schema_json: str = Field(repr=False)
    tools: tuple[ValidatedToolSnapshot, ...]
    http_targets: dict[str, str | PortableHttpTarget]
    http_operations: dict[str, dict[str, JsonValue]] = Field(default_factory=dict, repr=False)
    capability_description: CapabilityDescription


@dataclass(frozen=True, slots=True)
class ValidatedSource(ValidationOutcome):
    manifest: ValidatedManifestSnapshot = field(repr=False)


@dataclass(frozen=True, slots=True)
class DraftValidationReport:
    draft_id: UUID
    revision_id: UUID
    profile_id: str
    outcome: ValidationOutcome
