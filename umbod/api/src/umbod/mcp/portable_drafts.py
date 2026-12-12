from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from importlib.resources import files
from typing import Any, Protocol
from uuid import UUID

from fastmcp import FastMCP
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.dependencies import get_access_token, get_context
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool, ToolResult
from fastmcp.utilities.authorization import AuthContext
from mcp.types import ListToolsRequest
from pydantic import PrivateAttr
from starlette.requests import Request

from umbod.proxies import PydanticModel
from umbod.core.callers import AuthenticationProvenance, CallerContext, DeclaredIssuer, SubjectIdentity, UnavailableIssuer
from umbod.core.connectors.portable.draft_validation import DraftValidationUnavailable, PortableDraftValidation
from umbod.core.connectors.portable.draft_validation.ports import DraftSourceValidator
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthorRequired, DraftHeadChanged, DraftReadUnavailable,
    DraftRevisionNotFound, DraftWriteUnconfirmed, InvalidDraftSource, PortableConnectorDrafts, require_draft_author,
)
from umbod.core.connectors.portable.managed import (
    DatabaseManagedConnectorStore, ManagedSubmissionConflict, ManagedSubmissionInvalidRevision,
    ManagedSubmissionLookupUnavailable, ManagedSubmissionWriteUnconfirmed, PortableConnectorSubmit,
    UnsupportedManagedConfiguration, UnsupportedManagedManifest,
)
from umbod.core.diagnostics import (
    ApplicationFailure, ApplicationFailureKind, NoFailureContext, report_application_failure,
    report_optional_application_failure,
)
from umbod.core.persistence import Database
from umbod.core.responses import RetryAdvice, ToolErrorDetails
from umbod.core.signals import SignalPublisher
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.mcp.auth.agent_tokens import effective_oauth_provider
from umbod.mcp.auth.caller import authentication_provenance_for_token, caller_context_from_access_token
from umbod.mcp.auth.group_scope import AllMcpGroups
from umbod.mcp.auth.scoped_oauth import ScopedGoogleProvider
from umbod.mcp.auth.scoped_token import GroupScopedAccessToken
from umbod.mcp.connector_scope import CONNECTOR_SCOPED_HTTP_REQUEST, current_request_connector_scope
from umbod.mcp.responses.progress import operation_completed, operation_rejected_before_work, operation_started
from umbod.mcp.tools.errors import BuiltinToolAuthorizationDenied, BuiltinToolRejected
from umbod.mcp.tools.registration import McpObservedToolRegistrar, tool_result_is_error

from .portable_draft_contracts import (
    DRAFT_HEAD_OUTPUT, DRAFT_PAGE_OUTPUT, RECEIPT_OUTPUT, REPORT_OUTPUT, SOURCE_GUIDANCE,
    CreateDraftInput, ListDraftsInput, ReadDraftInput, SaveRevisionInput, SubmissionPresentation, SubmitRevisionInput, ValidateRevisionInput,
    draft_head_result, draft_page_result, receipt_result, report_result,
)
from .portable_draft_names import (
    CREATE_DRAFT, LIST_DRAFTS, PORTABLE_DRAFT_TOOL_NAMES, READ_DRAFT, SAVE_REVISION, SUBMIT_REVISION, VALIDATE_REVISION,
)

PORTABLE_AUTHORING_GUIDE_URI = "umbod://admin/portable-connectors/authoring"

_AUTHOR_GUIDANCE = "Sign in to MCP with a verified administrator identity."


def _verified_draft_caller(caller: CallerContext, provider: object) -> CallerContext:
    subject = caller.subject
    if (
        caller.authentication is AuthenticationProvenance.UPSTREAM_VERIFIED
        and type(provider) in (GoogleProvider, ScopedGoogleProvider)
        and isinstance(subject, SubjectIdentity)
        and isinstance(subject.issuer, UnavailableIssuer)
    ):
        return CallerContext(
            authentication=caller.authentication,
            subject=SubjectIdentity(issuer=DeclaredIssuer(value="https://accounts.google.com"), subject=subject.subject),
        )
    return caller


class PortableDraftSettings(Protocol):
    async def read_portable_connectors_enabled(self) -> bool: ...


class PortableDraftAccess:
    def __init__(
        self, server: FastMCP, settings: Callable[[], PortableDraftSettings], administrator_authorized: Callable[[], bool],
        *, allow_local_development: bool, application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        self._server = server
        self._settings = settings
        self._administrator_authorized = administrator_authorized
        self._allow_local_development = allow_local_development
        self._application_failures = application_failures

    def authorize(self, _context: AuthContext) -> bool:
        return self._has_author()

    def _has_author(self) -> bool:
        try:
            self._author()
        except DraftAuthorRequired:
            return False
        return True

    def _author(self) -> AdministratorDraftAuthor:
        try:
            context = get_context()
        except RuntimeError:
            raise DraftAuthorRequired() from None
        token = get_access_token()
        provider = self._server.auth
        if (
            context.fastmcp is not self._server or context.is_background_task or provider is None
            or token is None or not self._administrator_authorized() or current_request_connector_scope()
        ):
            raise DraftAuthorRequired()
        message = context.request_context
        request = message.request if message is not None else None
        if isinstance(request, Request) and request.scope.get(CONNECTOR_SCOPED_HTTP_REQUEST):
            raise DraftAuthorRequired()
        if isinstance(token, GroupScopedAccessToken) and not isinstance(token.group_scope, AllMcpGroups):
            raise DraftAuthorRequired()
        provenance = authentication_provenance_for_token(provider, token)
        caller = _verified_draft_caller(
            caller_context_from_access_token(token, provenance), effective_oauth_provider(provider, token),
        )
        return AdministratorDraftAuthor(require_draft_author(caller, allow_local_development=self._allow_local_development))

    async def check_access(self) -> bool:
        return self._has_author() and await self._read_enabled()

    async def _read_enabled(self) -> bool:
        settings = self._settings()
        try:
            return await settings.read_portable_connectors_enabled()
        except SettingsStorageUnavailable as error:
            report_application_failure(
                self._application_failures, ApplicationFailureKind.PORTABLE_DRAFT_SETTINGS, error, NoFailureContext(),
            )
            raise

    async def _enabled(self) -> bool:
        try:
            return await self._read_enabled()
        except SettingsStorageUnavailable:
            return False

    async def discoverable(self) -> bool:
        return self._has_author() and await self._enabled()

    async def authorize_resource(self, _context: AuthContext) -> bool:
        return await self.discoverable()

    async def require(self) -> AdministratorDraftAuthor:
        caller = self._author()
        if not await self._enabled():
            raise _rejected("portable_drafts_disabled", "Portable connector drafts are unavailable. Rediscover tools once an administrator has enabled them.", RetryAdvice.NEVER)
        return caller


class PortableDraftVisibility(Middleware):
    def __init__(self, access: Callable[[], Awaitable[bool]], names: frozenset[str]) -> None:
        self._access = access
        self._names = names

    async def on_list_tools(
        self, context: MiddlewareContext[ListToolsRequest], call_next: CallNext[ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        visible = await self._access()
        return [tool for tool in tools if visible or tool.name not in self._names]


class PortableDraftValidationRuntime:
    def __init__(
        self,
        *,
        open_validator: Callable[[], AbstractAsyncContextManager[DraftSourceValidator]],
        build_validation: Callable[[DraftSourceValidator], PortableDraftValidation],
        application_failures: SignalPublisher[ApplicationFailure],
    ) -> None:
        self._open_validator = open_validator
        self._build_validation = build_validation
        self._application_failures = application_failures
        self._validation: PortableDraftValidation | None = None

    @asynccontextmanager
    async def lifespan(self, authenticated_transport: bool) -> AsyncIterator[None]:
        if not authenticated_transport:
            yield
            return
        async with AsyncExitStack() as stack:
            try:
                validator = await stack.enter_async_context(self._open_validator())
                self._validation = self._build_validation(validator)
            except Exception as error:
                report_optional_application_failure(
                    self._application_failures, ApplicationFailureKind.PORTABLE_DRAFT_VALIDATION_STARTUP,
                    error, NoFailureContext(),
                )
            else:
                try:
                    yield
                finally:
                    self._validation = None
                return
            await stack.aclose()
            yield

    def current(self) -> PortableDraftValidation:
        if self._validation is None:
            raise DraftValidationUnavailable("Could not start draft validation")
        return self._validation


def _rejected(code: str, message: str, retry: RetryAdvice) -> BuiltinToolRejected:
    return BuiltinToolRejected(message, details=ToolErrorDetails(code=code, message=message, issues=()), retry=retry)


class PortableDraftTool[Command: PydanticModel](Tool):
    _access: PortableDraftAccess = PrivateAttr()
    _command: type[Command] = PrivateAttr()
    _execute: Callable[[AdministratorDraftAuthor, Command], Awaitable[ToolResult]] = PrivateAttr()

    def __init__(
        self, name: str, description: str, command: type[Command], output_schema: dict[str, Any],
        access: PortableDraftAccess, execute: Callable[[AdministratorDraftAuthor, Command], Awaitable[ToolResult]],
    ) -> None:
        super().__init__(
            name=name, description=description, parameters=command.model_json_schema(), output_schema=output_schema,
            auth=access.authorize,
        )
        self._access = access
        self._command = command
        self._execute = execute

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        try:
            caller = await self._access.require()
            command = self._command.model_validate(arguments)
            return await self._execute(caller, command)
        except DraftAuthorRequired:
            operation_rejected_before_work()
            raise BuiltinToolAuthorizationDenied(_AUTHOR_GUIDANCE, details=ToolErrorDetails(
                code="draft_author_required", message=_AUTHOR_GUIDANCE, issues=(),
            )) from None
        except InvalidDraftSource:
            operation_rejected_before_work()
            raise _rejected("invalid_draft_source", SOURCE_GUIDANCE, RetryAdvice.AFTER_CORRECTION) from None
        except DraftRevisionNotFound:
            operation_rejected_before_work()
            raise _rejected("draft_revision_not_found", "Draft or revision not found. Use identifiers from a draft visible to you or a successful save.", RetryAdvice.AFTER_CORRECTION) from None
        except DraftWriteUnconfirmed:
            raise _rejected("draft_write_unconfirmed", "The write may have committed. Do not retry blindly. If you cannot verify the outcome, stop and contact an administrator with the request ID.", RetryAdvice.INSPECT_BEFORE_RETRY) from None
        except DraftReadUnavailable:
            operation_rejected_before_work()
            if self.name in {LIST_DRAFTS, READ_DRAFT}:
                raise _rejected("draft_read_unavailable", "Drafts could not be read. Check service availability and try again.", RetryAdvice.INSPECT_BEFORE_RETRY) from None
            if self.name == VALIDATE_REVISION:
                raise _rejected("draft_validation_unavailable", "Could not read the draft or record validation. No write was attempted. Check service availability before trying again.", RetryAdvice.INSPECT_BEFORE_RETRY) from None
            raise _rejected("draft_read_unavailable", "Draft storage is unavailable. No write was attempted. Check service availability before trying again.", RetryAdvice.INSPECT_BEFORE_RETRY) from None
        except DraftValidationUnavailable:
            raise _rejected("draft_validation_unavailable", "Offline validation is unavailable. No draft was changed. Check service availability before validating this revision again.", RetryAdvice.INSPECT_BEFORE_RETRY) from None


def register_portable_drafts(
    server: FastMCP, registrar: McpObservedToolRegistrar, database: Database,
    settings: Callable[[], PortableDraftSettings], validation: PortableDraftValidationRuntime,
    administrator_authorized: Callable[[], bool], *,
    allow_local_development: bool, application_failures: SignalPublisher[ApplicationFailure],
    submission_presentation: SubmissionPresentation,
) -> None:
    access = PortableDraftAccess(
        server, settings, administrator_authorized,
        allow_local_development=allow_local_development, application_failures=application_failures,
    )
    drafts = PortableConnectorDrafts(DatabaseDraftStore(database))
    submission = PortableConnectorSubmit(drafts, validation.current, DatabaseManagedConnectorStore(database))

    @server.resource(
        PORTABLE_AUTHORING_GUIDE_URI,
        name="portable_connector_authoring",
        title="Portable connector authoring with the Umbod SDK",
        description="How to author and test a portable connector with the Umbod SDK, then draft, validate, and submit it.",
        mime_type="text/markdown",
        auth=access.authorize_resource,
    )
    def portable_connector_authoring() -> str:
        return files(__package__).joinpath("assets", "portable-connector-authoring.md").read_text(encoding="utf-8")

    async def list_drafts(caller: AdministratorDraftAuthor, command: ListDraftsInput) -> ToolResult:
        operation_started()
        cursor = command.after_draft_id
        page = await drafts.list_drafts(caller, command.limit, cursor if isinstance(cursor, UUID) else None)
        operation_completed()
        return draft_page_result(page)

    async def read_draft(caller: AdministratorDraftAuthor, command: ReadDraftInput) -> ToolResult:
        operation_started()
        head = await drafts.read_draft(caller, command.draft_id)
        operation_completed()
        return draft_head_result(head)

    async def create(caller: AdministratorDraftAuthor, command: CreateDraftInput) -> ToolResult:
        operation_started()
        receipt = await drafts.create(caller, command.source)
        operation_completed()
        return receipt_result(receipt)

    async def save(caller: AdministratorDraftAuthor, command: SaveRevisionInput) -> ToolResult:
        operation_started()
        result = await drafts.save_revision(
            caller, command.draft_id, command.expected_revision_id, command.source,
        )
        if isinstance(result, DraftHeadChanged):
            operation_rejected_before_work()
            raise _rejected("draft_head_changed", "The expected revision is no longer current. Read the latest head with portable_connector_read_draft and reconcile your changes before saving; do not blindly retry.", RetryAdvice.AFTER_CORRECTION) from None
        operation_completed()
        return receipt_result(result)

    async def validate(caller: AdministratorDraftAuthor, command: ValidateRevisionInput) -> ToolResult:
        validator = validation.current()
        operation_started()
        report = await validator.validate_revision(caller, command.draft_id, command.revision_id)
        operation_completed()
        return report_result(report)

    async def submit(caller: AdministratorDraftAuthor, command: SubmitRevisionInput) -> ToolResult:
        operation_started()
        try:
            result = await submission.submit(caller, command.draft_id, command.revision_id)
        except (DraftReadUnavailable, DraftValidationUnavailable, ManagedSubmissionLookupUnavailable):
            operation_rejected_before_work()
            raise _rejected("portable_submission_unavailable", "Submission could not confirm the revision or its offline validation. Check service availability or validate the revision before retrying.", RetryAdvice.INSPECT_BEFORE_RETRY) from None
        except UnsupportedManagedManifest:
            operation_rejected_before_work()
            raise _rejected("portable_submission_unsupported_manifest", "Submit a version 2 portable manifest with bounded display metadata and at most 16 HTTP targets.", RetryAdvice.AFTER_CORRECTION) from None
        except UnsupportedManagedConfiguration:
            operation_rejected_before_work()
            raise _rejected("portable_submission_unsupported_configuration", "Use a flat, closed configuration object with bounded noncredential string fields. Only titles, length bounds, and string enums are supported on fields.", RetryAdvice.AFTER_CORRECTION) from None
        except ManagedSubmissionWriteUnconfirmed:
            raise _rejected("portable_submission_write_unconfirmed", "The submission may have committed. Do not retry blindly. If you cannot verify the outcome, contact an administrator with the request ID.", RetryAdvice.INSPECT_BEFORE_RETRY) from None
        if isinstance(result, ManagedSubmissionInvalidRevision):
            operation_rejected_before_work()
            raise _rejected("portable_submission_invalid_revision", "The saved revision did not pass offline validation. Validate it for correction guidance before saving and submitting a new revision.", RetryAdvice.AFTER_CORRECTION) from None
        if isinstance(result, ManagedSubmissionConflict):
            operation_rejected_before_work()
            raise _rejected("portable_submission_conflict", "This draft already has a different submitted revision. Only the original submitted revision can be resubmitted.", RetryAdvice.AFTER_CORRECTION) from None
        operation_completed()
        return await submission_presentation.render(result)

    tools = (
        PortableDraftTool(LIST_DRAFTS, "List shared portable connector drafts without source. Includes each head's authorship and last explicitly recorded validation status, if any. If next_after_draft_id is non-null, pass it as after_draft_id to see more.", ListDraftsInput, DRAFT_PAGE_OUTPUT.json_schema(), access, list_drafts),
        PortableDraftTool(READ_DRAFT, "Read the exact current source and metadata of an accessible draft. Use head_revision_id when saving against this source or validating or submitting this revision. Reading does not run source.", ReadDraftInput, DRAFT_HEAD_OUTPUT.json_schema(), access, read_draft),
        PortableDraftTool(CREATE_DRAFT, f"Create a portable connector draft shared with all instance administrators and save its first immutable revision. Saving does not run source or publish a tool. {SOURCE_GUIDANCE} See the SDK authoring guide at {PORTABLE_AUTHORING_GUIDE_URI}.", CreateDraftInput, RECEIPT_OUTPUT.json_schema(), access, create),
        PortableDraftTool(SAVE_REVISION, f"Save a complete replacement of a shared draft as an immutable revision. Use the exact current head as expected_revision_id; stale edits are rejected. Saving does not change a published connector. {SOURCE_GUIDANCE}", SaveRevisionInput, RECEIPT_OUTPUT.json_schema(), access, save),
        PortableDraftTool(VALIDATE_REVISION, "Check an exact saved revision of an accessible draft, even if the head has moved. Checks the manifest and handler signatures and records valid, invalid, or inconclusive for that revision and profile. Handler imports are advisory; no handler, configuration check, network request, or publication occurs.", ValidateRevisionInput, REPORT_OUTPUT.json_schema(), access, validate),
        PortableDraftTool(SUBMIT_REVISION, "Submit an exact saved revision from a shared draft for offline validation and creation of an inactive managed connector. Repeating the same submission returns its original receipt without changing the connector; submitting a different revision of that draft conflicts. This does not publish or update a connector, or grant network access." + submission_presentation.description_suffix, SubmitRevisionInput, submission_presentation.output_schema, access, submit),
    )
    for tool in tools:
        registrar.register_tool(tool, result_is_error=tool_result_is_error, operation_names=frozenset(), builtin_response=True)
    server.add_middleware(PortableDraftVisibility(access.discoverable, PORTABLE_DRAFT_TOOL_NAMES))
