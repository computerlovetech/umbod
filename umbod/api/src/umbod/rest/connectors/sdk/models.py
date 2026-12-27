from typing import Annotated, Literal
from uuid import UUID

from pydantic import MISSING, ConfigDict, Field, JsonValue

from umbod.core.administrator.connectors.inventory import Installation, installation
from umbod.core.connectors.sdk.draft_validation.models import (
    AbsentOutputSchema, DeclaredOutputSchema,
)
from umbod.proxies import Model
from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision, RevisionDependencies
from umbod.core.connectors.sdk.managed.revision_comparison import (
    ConfigurationRetention, ConnectionTestComparison, ContractBlocker, PromptComparison, ResourceComparison,
    ToolBlockerCode, ToolContractChange, ToolContractField,
    ToolPolicyBlocker, UnchangedConfigurationSchema,
)
from umbod.core.connectors.sdk.managed.revision_review import SdkRevisionReviewReport, SdkRevisionStatus

from .target_interfaces import TargetDependencies, TargetReplacements, dependencies


class InspectRevisionInput(Model):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    candidate_revision_id: UUID = Field(strict=False)
    expected_active_revision_id: UUID = Field(strict=False)

    def command(self, managed_id: UUID) -> ApplySdkRevision:
        return ApplySdkRevision(managed_id, self.candidate_revision_id, self.expected_active_revision_id)


class ApplyRevisionInput(TargetReplacements, InspectRevisionInput):
    review_id: str = Field(default_factory=str, pattern=r"^[a-f0-9]{64}$")

    def command(self, managed_id: UUID) -> ApplySdkRevision:
        return self.with_replacements(super().command(managed_id), self.review_id)


class ActiveRevisionResponse(Model):
    active_revision_id: UUID


class RevisionStatusResponse(Model):
    active_revision_id: UUID
    candidate_revision_id: UUID | Literal[None]
    published: bool
    authoring_enabled: bool
    installation: Installation | MISSING = MISSING


def revision_status_response(status: SdkRevisionStatus) -> RevisionStatusResponse:
    return RevisionStatusResponse(
        active_revision_id=status.active_revision_id,
        candidate_revision_id=status.candidate if isinstance(status.candidate, UUID) else None,
        published=status.published,
        authoring_enabled=status.authoring_enabled,
        installation=installation(status.origin, revision_enabled=status.revision_enabled),
    )


class RevisionTextChange(Model):
    field: Literal["description", "upload"]
    before: str
    after: str


class RevisionInputSchemaChange(Model):
    field: Literal["input_schema"]
    before: dict[str, JsonValue]
    after: dict[str, JsonValue]


type RevisionOutputDeclaration = dict[str, JsonValue] | Literal[None]


class RevisionOutputSchemaChange(Model):
    field: Literal["output_schema"]
    before: RevisionOutputDeclaration
    after: RevisionOutputDeclaration


type RevisionToolFieldChange = Annotated[
    RevisionTextChange | RevisionInputSchemaChange | RevisionOutputSchemaChange,
    Field(discriminator="field"),
]


class RevisionToolChange(Model):
    operation_name: str
    fields: tuple[RevisionToolFieldChange, ...]


class RevisionToolsComparison(Model):
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[RevisionToolChange, ...]


class RevisionConfigurationComparison(Model):
    schema_changed: bool
    saved_configuration: ConfigurationRetention


class RevisionContractBlocker(Model):
    code: ContractBlocker


class RevisionOperationBlocker(Model):
    code: ToolBlockerCode | Literal["ask_policy"]
    operation_name: str


class RevisionReviewResponse(TargetDependencies):
    active_revision_id: UUID
    candidate_revision_id: UUID
    tools: RevisionToolsComparison
    configuration: RevisionConfigurationComparison
    blockers: tuple[RevisionContractBlocker | RevisionOperationBlocker, ...]
    prompts: PromptComparison
    resources: ResourceComparison
    connection_test: ConnectionTestComparison
    runtime_checks: Literal["not_run"]


def revision_review_response(report: SdkRevisionReviewReport[RevisionDependencies]) -> RevisionReviewResponse:
    comparison = report.comparison
    return RevisionReviewResponse(
        active_revision_id=report.active_revision_id,
        candidate_revision_id=report.candidate_revision_id,
        tools=RevisionToolsComparison(
            added=tuple(tool.operation_name for tool in comparison.tools.added),
            removed=tuple(tool.operation_name for tool in comparison.tools.removed),
            changed=tuple(_tool_change_response(change) for change in comparison.tools.changed),
        ),
        configuration=RevisionConfigurationComparison(
            schema_changed=not isinstance(comparison.configuration.schema_change, UnchangedConfigurationSchema),
            saved_configuration=comparison.configuration.saved_configuration,
        ),
        blockers=(
            *(_blocker_response(blocker) for blocker in comparison.blockers),
            *(RevisionOperationBlocker(code="ask_policy", operation_name=name) for name in report.ask_operation_names),
        ),
        prompts=comparison.prompts,
        resources=comparison.resources,
        connection_test=comparison.connection_test,
        runtime_checks=comparison.runtime_checks,
        **dict(dependencies(report)),
    )


def _blocker_response(blocker: ContractBlocker | ToolPolicyBlocker) -> RevisionContractBlocker | RevisionOperationBlocker:
    if isinstance(blocker, ToolPolicyBlocker):
        return RevisionOperationBlocker(code=blocker.code, operation_name=blocker.operation_name)
    return RevisionContractBlocker(code=blocker)


def _tool_change_response(change: ToolContractChange) -> RevisionToolChange:
    return RevisionToolChange(
        operation_name=change.before.operation_name,
        fields=tuple(_tool_field_response(change, field) for field in change.fields),
    )


def _tool_field_response(change: ToolContractChange, field: ToolContractField) -> RevisionToolFieldChange:
    before, after = change.before, change.after
    match field:
        case "description":
            return RevisionTextChange(field=field, before=before.description, after=after.description)
        case "upload":
            return RevisionTextChange(field=field, before=before.upload, after=after.upload)
        case "input_schema":
            return RevisionInputSchemaChange(field=field, before=before.input_schema, after=after.input_schema)
        case "output_schema":
            return RevisionOutputSchemaChange(
                field=field, before=_output_schema(before.output_schema), after=_output_schema(after.output_schema),
            )


def _output_schema(output: AbsentOutputSchema | DeclaredOutputSchema) -> RevisionOutputDeclaration:
    return output.json_schema if isinstance(output, DeclaredOutputSchema) else None
