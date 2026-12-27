from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired, TypedDict
from uuid import UUID

from fastmcp.tools import ToolResult
from mcp.types import TextContent
from pydantic import MISSING, ConfigDict, Field, StrictStr, TypeAdapter
from umbod_sdk.connector_sources.assets import MAX_EXTRA_FILES

from umbod.proxies import Model
from umbod.core.connectors.sdk.draft_validation import DraftDiagnostic, DraftValidationReport, ValidationChecks
from umbod.core.connectors.sdk.draft_validation.models import DiagnosticStage, ValidationStatus
from umbod.core.connectors.sdk.drafts import (
    MAX_DRAFT_SOURCE_BYTES, DraftAuthor, DraftHead, DraftMetadata, DraftPage, DraftReceipt, DraftValidationSummary,
)
from umbod.core.connectors.sdk.managed import ManagedConnectorReceipt
from umbod.core.connectors.sdk.source import ConnectorSource, as_bundle, make_source

SOURCE_GUIDANCE = (
    "Provide nonblank connector.py text in source and up to 15 optional helper or asset texts in files. "
    "Omitting files or sending {} removes all extras. Maximum 64 KiB total in UTF-8. No NULs or secrets."
)
_FILES_GUIDANCE = (
    "Complete replacement map of filenames to text. Use unique names ignoring case, up to 64 ASCII characters: "
    "start with a letter, then letters, digits or underscores and .py, .txt or .json. "
    "The only SVG allowed is icon.svg (16 KiB, 128 elements, depth 8). Use an SVG namespace root with "
    "positive viewBox dimensions, static groups, basic shapes and paths with literal colors or none. "
    "No styles, links, scripts, events, animation, entities or processing instructions. "
    "No paths in filenames, device names, connector.py or Python names reserved by Python, the SDK or sandbox."
)
_DraftFiles = Annotated[dict[StrictStr, StrictStr], Field(strict=True, max_length=MAX_EXTRA_FILES, description=_FILES_GUIDANCE)]
DRAFT_ID_GUIDANCE = "Draft UUID returned by sdk_connector_list_drafts or sdk_connector_create_draft."


class CreateDraftInput(Model):
    model_config = ConfigDict(extra="forbid")

    source: Annotated[StrictStr, Field(min_length=1, max_length=MAX_DRAFT_SOURCE_BYTES, description=SOURCE_GUIDANCE, repr=False)]
    files: _DraftFiles = Field(default_factory=dict, repr=False)

    def connector_source(self) -> ConnectorSource:
        return make_source(self.source, self.files)


class SaveRevisionInput(CreateDraftInput):
    draft_id: Annotated[UUID, Field(description=DRAFT_ID_GUIDANCE)]
    expected_revision_id: Annotated[UUID, Field(description="Head revision UUID from sdk_connector_read_draft or a successful save. Stale revisions cannot be overwritten.")]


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
    files: NotRequired[_DraftFiles]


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
    bundle = as_bundle(head.source)
    payload = DraftHeadOutput(**_draft_output(head.metadata), source=bundle.entry)
    if bundle.files:
        payload["files"] = dict(bundle.files)
    return ToolResult(structured_content=DRAFT_HEAD_OUTPUT.dump_python(payload, mode="json"))


def draft_page_result(page: DraftPage) -> ToolResult:
    cursor = page.next_after_draft_id
    payload = DraftPageOutput(
        drafts=[_draft_output(draft) for draft in page.drafts],
        next_after_draft_id=cursor if isinstance(cursor, UUID) else None,
    )
    return ToolResult(structured_content=DRAFT_PAGE_OUTPUT.dump_python(payload, mode="json"))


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
