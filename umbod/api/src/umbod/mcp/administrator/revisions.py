from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from pydantic import MISSING

from umbod.core.administrator.connectors.inventory import Installation, installation
from umbod.core.administrator import AdministratorAccess, AdministratorAccessDenied
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.models import SdkReference
from umbod.core.connectors.sdk.draft_validation import DraftValidationUnavailable
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DraftAuthorRequired
from umbod.core.connectors.sdk.managed.http_revision import ApplySdkRevision, RevisionDependencies
from umbod.core.connectors.sdk.managed.revision_application import (
    SdkRevisionApplication, RevisionApplicationStore, RevisionApplyError, RevisionApplyErrorCode,
)
from umbod.core.connectors.sdk.managed.readiness_ports import ManagedSdkPreparationRuntime
from umbod.core.connectors.sdk.managed.revision_comparison import (
    ConfigurationRetention, ConnectionTestComparison, ContractBlocker, PromptComparison, ResourceComparison,
    ToolBlockerCode, ToolContractField, ToolPolicyBlocker, UnchangedConfigurationSchema,
)
from umbod.mcp.sdk_targets import REVISION_GUIDANCE, TargetComparison, compare_targets
from umbod.core.connectors.sdk.managed.revision_inspection import managed_revision_inspection
from umbod.core.connectors.sdk.managed.revision_review import (
    SdkRevisionReview, SdkRevisionReviewReport, RevisionDisposition, RevisionReviewReader, RevisionStatusReader,
)
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.core.persistence import Database
from umbod.core.responses import RetryAdvice
from umbod.core.system_settings import SettingsStorageUnavailable
from umbod.mcp.sdk_drafts import SdkDraftAccess, SdkDraftValidationRuntime
from umbod.mcp.tools.errors import operation_rejected
from umbod.proxies import Model


class RevisionStatus(Model):
    connector: SdkReference
    active_revision_id: UUID
    candidate_revision_id: UUID | Literal["no_candidate"]
    published: bool
    authoring_enabled: bool
    installation: Installation | MISSING = MISSING


class RevisionApplied(Model):
    connector: SdkReference
    previous_active_revision_id: UUID
    active_revision_id: UUID


class RevisionReviewRequired(Model):
    status: Literal["review_required"]
    connector: SdkReference
    expected_active_revision_id: UUID
    candidate_revision_id: UUID
    review_url: str
    next_action: str


RevisionApplicationResult = RevisionApplied | RevisionReviewRequired


class ChangedTool(Model):
    operation_name: str
    fields: tuple[ToolContractField, ...]


class OperationBlocker(Model):
    code: ToolBlockerCode | Literal["ask_policy"]
    operation_name: str


class RevisionComparison(TargetComparison):
    connector: SdkReference
    active_revision_id: UUID
    candidate_revision_id: UUID
    added_tools: tuple[str, ...]
    removed_tools: tuple[str, ...]
    changed_tools: tuple[ChangedTool, ...]
    prompts: PromptComparison
    resources: ResourceComparison
    connection_test: ConnectionTestComparison
    configuration_schema_changed: bool
    saved_configuration: ConfigurationRetention
    blockers: tuple[ContractBlocker | OperationBlocker, ...]
    runtime_checks: Literal["not_run"]
    disposition: RevisionDisposition
    next_action: str


_NEXT_ACTION = {
    RevisionDisposition.BLOCKED: "Resolve blockers and inspect again before applying.",
    RevisionDisposition.DIRECT: "Use apply_sdk_revision with the same revision IDs to run runtime checks and switch.",
    RevisionDisposition.BROWSER_REVIEW: (
        "Shared code can change how existing capabilities use targets, even with retained bindings. "
        "Use apply_sdk_revision with the same IDs to obtain a browser review link."
    ),
}


def _comparison(connector: SdkReference, report: SdkRevisionReviewReport[RevisionDependencies]) -> RevisionComparison:
    comparison = report.comparison
    return RevisionComparison(
        connector=connector, active_revision_id=report.active_revision_id, candidate_revision_id=report.candidate_revision_id,
        added_tools=tuple(tool.operation_name for tool in comparison.tools.added),
        removed_tools=tuple(tool.operation_name for tool in comparison.tools.removed),
        changed_tools=tuple(ChangedTool(operation_name=item.before.operation_name, fields=item.fields) for item in comparison.tools.changed),
        prompts=comparison.prompts,
        resources=comparison.resources,
        connection_test=comparison.connection_test,
        configuration_schema_changed=not isinstance(comparison.configuration.schema_change, UnchangedConfigurationSchema),
        saved_configuration=comparison.configuration.saved_configuration,
        blockers=(
            *(OperationBlocker(code=item.code, operation_name=item.operation_name) if isinstance(item, ToolPolicyBlocker)
              else item for item in comparison.blockers),
            *(OperationBlocker(code="ask_policy", operation_name=name) for name in report.ask_operation_names),
        ),
        **dict(compare_targets(report)), runtime_checks=comparison.runtime_checks,
        disposition=report.disposition, next_action=_NEXT_ACTION[report.disposition],
    )


class RevisionOperations:
    def __init__(
        self, access: AdministratorAccess, authors: SdkDraftAccess, database: Database,
        validation: SdkDraftValidationRuntime, status: RevisionStatusReader, reviews: RevisionReviewReader[ApplySdkRevision, RevisionDependencies],
        application_store: RevisionApplicationStore[ApplySdkRevision, RevisionDependencies], runtime: Callable[[], AbstractAsyncContextManager[ManagedSdkPreparationRuntime]],
        workspace_origin: str,
    ) -> None:
        self._workspace_origin = workspace_origin
        self._access = access
        self._authors = authors
        self._database = database
        self._validation = validation
        self._status = status
        self._reviews = reviews
        self._application_store = application_store
        self._runtime = runtime

    @asynccontextmanager
    async def _authorize(self, principal: AdministratorPrincipal, connector: SdkReference, *, require_enabled: bool) -> AsyncIterator[AdministratorDraftAuthor]:
        self._access.require(principal)
        try:
            author = self._authors.require_author()
            if require_enabled and not await self._authors.check_access():
                status = await self._status.read_status(managed_id_from_permission_id(connector.connector_id), authoring_enabled=False)
                if not status.revision_enabled:
                    raise RevisionApplyError(RevisionApplyErrorCode.DRAFTS_DISABLED)
            yield author
        except DraftAuthorRequired:
            raise AdministratorAccessDenied() from None
        except RevisionApplyError as error:
            if error.code == RevisionApplyErrorCode.WRITE_UNCONFIRMED:
                raise operation_rejected(
                    error.code.value, "The switch is unconfirmed. Use read_sdk_revision_status before retrying.",
                    RetryAdvice.INSPECT_BEFORE_RETRY,
                ) from None
            if error.code == RevisionApplyErrorCode.STATE_CHANGED:
                raise operation_rejected(
                    error.code.value, "Use read_sdk_revision_status and inspect the current pair again.",
                    RetryAdvice.AFTER_CORRECTION,
                ) from None
            if error.code == RevisionApplyErrorCode.UNAVAILABLE:
                raise operation_rejected(
                    error.code.value, "Revision evidence is unavailable. Check storage and validation availability before retrying.",
                    RetryAdvice.INSPECT_BEFORE_RETRY,
                ) from None
            if error.code == RevisionApplyErrorCode.DRAFTS_DISABLED:
                raise operation_rejected(
                    error.code.value, "Enable SDK authoring before comparing or applying revisions.", RetryAdvice.NEVER,
                ) from None
            raise operation_rejected(
                error.code.value, "Check list_connectors and read_sdk_revision_status before comparing or applying revisions again.",
                RetryAdvice.AFTER_CORRECTION,
            ) from None
        except (DraftValidationUnavailable, SettingsStorageUnavailable):
            raise operation_rejected(
                "sdk_revision_unavailable", "Revision processing is unavailable. Check authoring availability before retrying.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            ) from None

    async def status(self, principal: AdministratorPrincipal, connector: SdkReference) -> RevisionStatus:
        async with self._authorize(principal, connector, require_enabled=False):
            status = await self._status.read_status(
                managed_id_from_permission_id(connector.connector_id), authoring_enabled=await self._authors.check_access(),
            )
            return RevisionStatus(
                connector=connector, active_revision_id=status.active_revision_id, published=status.published,
                authoring_enabled=status.authoring_enabled,
                installation=installation(status.origin, revision_enabled=status.revision_enabled),
                candidate_revision_id=status.candidate if isinstance(status.candidate, UUID) else "no_candidate",
            )

    async def _inspect(
        self, author: AdministratorDraftAuthor, command: ApplySdkRevision,
    ) -> SdkRevisionReviewReport[RevisionDependencies]:
        review = SdkRevisionReview(
            self._reviews, managed_revision_inspection(self._database, self._validation.current()), self._authors.check_access,
        )
        return await review.inspect(author, command)

    async def compare(
        self, principal: AdministratorPrincipal, connector: SdkReference, active: UUID, candidate: UUID,
    ) -> RevisionComparison:
        async with self._authorize(principal, connector, require_enabled=True) as author:
            command = ApplySdkRevision(managed_id_from_permission_id(connector.connector_id), candidate, active)
            return _comparison(connector, await self._inspect(author, command))

    async def apply(
        self, principal: AdministratorPrincipal, connector: SdkReference, active: UUID, candidate: UUID,
    ) -> RevisionApplicationResult:
        async with self._authorize(principal, connector, require_enabled=True) as author:
            command = ApplySdkRevision(managed_id_from_permission_id(connector.connector_id), candidate, active)
            report = await self._inspect(author, command)
            if report.disposition == RevisionDisposition.BLOCKED:
                raise operation_rejected(
                    "sdk_revision_blocked", "Use inspect_sdk_revision to resolve blockers before applying.",
                    RetryAdvice.AFTER_CORRECTION,
                )
            if report.disposition == RevisionDisposition.BROWSER_REVIEW:
                status = await self._status.read_status(command.connector_id, authoring_enabled=await self._authors.check_access())
                if status.active_revision_id != active or status.candidate != candidate:
                    raise RevisionApplyError(RevisionApplyErrorCode.STATE_CHANGED)
                query = urlencode({
                    "connector": command.connector_id, "expected_active_revision_id": active,
                    "candidate_revision_id": candidate, "review_id": report.review_id,
                })
                return RevisionReviewRequired(
                    status="review_required", connector=connector, expected_active_revision_id=active,
                    candidate_revision_id=candidate, review_url=f"{self._workspace_origin}/admin/sdk-connectors?{query}",
                    next_action=REVISION_GUIDANCE,
                )
            async with self._runtime() as runtime:
                application = SdkRevisionApplication(
                    self._application_store, managed_revision_inspection(self._database, self._validation.current()), runtime,
                )
                result = await application.apply(author, command)
            return RevisionApplied(
                connector=connector, previous_active_revision_id=result.previous_active_revision_id,
                active_revision_id=result.active_revision_id,
            )
