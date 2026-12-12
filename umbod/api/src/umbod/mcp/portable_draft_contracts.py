from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired, TypedDict
from uuid import UUID

from fastmcp.tools import ToolResult
from mcp.types import TextContent
from pydantic import MISSING, ConfigDict, Field, TypeAdapter

from umbod.proxies import Model
from umbod.core.connectors.portable.draft_validation import DraftDiagnostic, DraftValidationReport, ValidationChecks
from umbod.core.connectors.portable.draft_validation.models import DiagnosticStage, ValidationStatus
from umbod.core.connectors.portable.drafts import (
    MAX_DRAFT_SOURCE_BYTES, DraftAuthor, DraftHead, DraftMetadata, DraftPage, DraftReceipt, DraftValidationSummary,
)
from umbod.core.connectors.portable.managed import ManagedConnectorReceipt

SOURCE_GUIDANCE = "Provide complete, nonblank Python source as text (maximum 64 KiB in UTF-8). Do not include secrets."
DRAFT_ID_GUIDANCE = "Draft UUID returned by portable_connector_list_drafts or portable_connector_create_draft."


class CreateDraftInput(Model):
    model_config = ConfigDict(extra="forbid")

    source: Annotated[str, Field(min_length=1, max_length=MAX_DRAFT_SOURCE_BYTES, description=SOURCE_GUIDANCE)]


class SaveRevisionInput(CreateDraftInput):
    draft_id: Annotated[UUID, Field(description=DRAFT_ID_GUIDANCE)]
    expected_revision_id: Annotated[UUID, Field(description="Head revision UUID from portable_connector_read_draft or a successful save. Stale revisions cannot be overwritten.")]


class ValidateRevisionInput(Model):
    model_config = ConfigDict(extra="forbid")

    draft_id: Annotated[UUID, Field(description=DRAFT_ID_GUIDANCE)]
    revision_id: Annotated[UUID, Field(description="Exact saved revision UUID to check, even if the head has moved.")]


class SubmitRevisionInput(Model):
    model_config = ConfigDict(extra="forbid")

    draft_id: Annotated[UUID, Field(description=DRAFT_ID_GUIDANCE)]
    revision_id: Annotated[UUID, Field(description="Exact saved revision UUID to submit, even if the head has moved.")]


class ListDraftsInput(Model):
    model_config = ConfigDict(extra="forbid")

    limit: Annotated[int, Field(strict=True, ge=1, le=100, description="Maximum drafts per page. Defaults to 50.")] = 50
    after_draft_id: Annotated[UUID | MISSING, Field(description="Exclusive continuation UUID from next_after_draft_id. Omit for the first page.")] = MISSING


class ReadDraftInput(Model):
    model_config = ConfigDict(extra="forbid")

    draft_id: Annotated[UUID, Field(description=DRAFT_ID_GUIDANCE)]


class DraftAuthorOutput(TypedDict):
    issuer: str
    subject: str


class DraftValidationOutput(TypedDict):
    status: ValidationStatus
    profile_id: str


class DraftMetadataOutput(TypedDict):
    draft_id: UUID
    visibility: Literal["shared"]
    head_revision_id: UUID
    source_sha256: str
    created_by: DraftAuthorOutput
    head_authored_by: DraftAuthorOutput
    validation: DraftValidationOutput | None


class DraftHeadOutput(DraftMetadataOutput):
    source: Annotated[str, Field(max_length=MAX_DRAFT_SOURCE_BYTES)]


class DraftPageOutput(TypedDict):
    drafts: Annotated[list[DraftMetadataOutput], Field(max_length=100)]
    next_after_draft_id: UUID | None


class ValidationDiagnosticOutput(TypedDict):
    code: str
    stage: DiagnosticStage
    severity: Literal["error", "warning"]
    message: str
    action: NotRequired[str]
    line: NotRequired[Annotated[int, Field(ge=1)]]
    column: NotRequired[Annotated[int, Field(ge=1)]]


class ValidationReportOutput(TypedDict):
    draft_id: UUID
    revision_id: UUID
    profile_id: str
    status: ValidationStatus
    checks: ValidationChecks
    diagnostics: Annotated[list[ValidationDiagnosticOutput], Field(max_length=20)]
    diagnostics_truncated: bool


RECEIPT_OUTPUT = TypeAdapter(DraftReceipt)
REPORT_OUTPUT = TypeAdapter(ValidationReportOutput)
SUBMIT_OUTPUT = TypeAdapter(ManagedConnectorReceipt)
DRAFT_HEAD_OUTPUT = TypeAdapter(DraftHeadOutput)
DRAFT_PAGE_OUTPUT = TypeAdapter(DraftPageOutput)


@dataclass(frozen=True)
class SubmissionPresentation:
    render: Callable[[ManagedConnectorReceipt], Awaitable[ToolResult]]
    output_schema: dict[str, Any]
    description_suffix: str


def _author_output(author: DraftAuthor) -> DraftAuthorOutput:
    return DraftAuthorOutput(issuer=author.issuer, subject=author.subject)


def _draft_output(metadata: DraftMetadata) -> DraftMetadataOutput:
    validation = metadata.validation
    return DraftMetadataOutput(
        draft_id=metadata.draft_id, visibility=metadata.visibility, head_revision_id=metadata.head_revision_id,
        source_sha256=metadata.source_sha256, created_by=_author_output(metadata.created_by),
        head_authored_by=_author_output(metadata.head_authored_by),
        validation=DraftValidationOutput(status=validation.status, profile_id=validation.profile_id)
        if isinstance(validation, DraftValidationSummary) else None,
    )


def draft_head_result(head: DraftHead) -> ToolResult:
    payload = DraftHeadOutput(**_draft_output(head.metadata), source=head.source)
    return ToolResult(structured_content=DRAFT_HEAD_OUTPUT.dump_python(payload, mode="json"))


def draft_page_result(page: DraftPage) -> ToolResult:
    cursor = page.next_after_draft_id
    payload = DraftPageOutput(
        drafts=[_draft_output(draft) for draft in page.drafts],
        next_after_draft_id=cursor if isinstance(cursor, UUID) else None,
    )
    return ToolResult(structured_content=DRAFT_PAGE_OUTPUT.dump_python(payload, mode="json"))


async def submit_result(receipt: ManagedConnectorReceipt) -> ToolResult:
    return ToolResult(structured_content=SUBMIT_OUTPUT.dump_python(receipt, mode="json"))


STANDARD_SUBMISSION = SubmissionPresentation(
    render=submit_result, output_schema=SUBMIT_OUTPUT.json_schema(), description_suffix="",
)


def receipt_result(receipt: DraftReceipt) -> ToolResult:
    return ToolResult(structured_content=RECEIPT_OUTPUT.dump_python(receipt, mode="json"))


def _diagnostic_output(diagnostic: DraftDiagnostic) -> ValidationDiagnosticOutput:
    result = ValidationDiagnosticOutput(
        code=diagnostic.code, stage=diagnostic.stage, severity=diagnostic.severity, message=diagnostic.message,
    )
    if diagnostic.action:
        result["action"] = diagnostic.action
    if diagnostic.positions:
        position = diagnostic.positions[0]
        result.update(line=position.line, column=position.column)
    return result


def report_result(report: DraftValidationReport) -> ToolResult:
    outcome = report.outcome
    diagnostics = [_diagnostic_output(diagnostic) for diagnostic in outcome.diagnostics]
    payload = ValidationReportOutput(
        draft_id=report.draft_id, revision_id=report.revision_id, profile_id=report.profile_id,
        status=outcome.status, checks=outcome.checks, diagnostics=diagnostics,
        diagnostics_truncated=outcome.diagnostics_truncated,
    )
    text = [f"Offline validation: {outcome.status} for this saved revision and profile. Handler imports are advisory. Umbod did not invoke any handler or configuration check, and nothing was published."]
    text.extend(f"{item['message']} {item.get('action', '')}".rstrip() for item in diagnostics)
    if outcome.diagnostics_truncated:
        text.append("Additional diagnostics were omitted.")
    return ToolResult(
        content=[TextContent(type="text", text="\n".join(text))],
        structured_content=REPORT_OUTPUT.dump_python(payload, mode="json"),
    )
