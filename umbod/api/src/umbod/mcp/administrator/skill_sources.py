from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Never, Protocol
from uuid import UUID

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.responses import RetryAdvice
from umbod.core.skills.configuration import SkillSourceConfigurationFailure
from umbod.core.skills.deletion import SkillSourceDeletion
from umbod.core.skills.ports import SkillSnapshotStore, SkillSourceAccessChecker, SkillSourceConfigurationStore, SkillSourceReader
from umbod.core.skills.setup import SkillSourceSetup
from umbod.core.skills.sources import SkillImportConflict, SkillSourceReadFailure
from umbod.core.skills.summaries import (
    SkillSourceIdentity, SkillSourceResponse, SkillSyncPreviewResponse, SkillSyncStatusResponse,
)
from umbod.core.skills.sync import SkillSync
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import operation_rejected
from umbod.proxies import Model

from .principal import current_administrator_is_verified, current_skill_setup_owner


class SkillSourceGateway(SkillSourceAccessChecker, SkillSourceReader, Protocol):
    pass


type OpenSkillReader = Callable[[], AbstractAsyncContextManager[SkillSourceGateway]]


class SkillSourcePage(Model):
    items: tuple[SkillSourceIdentity, ...]
    total: int


class SkillSourceReport(Model):
    source: SkillSourceResponse
    sync: SkillSyncStatusResponse


def reject_skill_failure(error: SkillSourceConfigurationFailure | SkillImportConflict | SkillSourceReadFailure) -> Never:
    operation_rejected_before_work()
    if error in (SkillImportConflict.STORAGE_UNAVAILABLE, SkillSourceConfigurationFailure.STORAGE_UNAVAILABLE):
        raise operation_rejected(error.value, "Skill source storage is unavailable. Try reading again later.", RetryAdvice.AFTER_BACKOFF)
    if error in (SkillSourceConfigurationFailure.NOT_FOUND, SkillImportConflict.SOURCE_NOT_FOUND):
        raise operation_rejected("skill_source_not_found", "Use an exact ID from list_skill_sources.", RetryAdvice.AFTER_CORRECTION)
    if error is SkillImportConflict.CANDIDATE_NOT_PENDING:
        raise operation_rejected(error.value, "The candidate is no longer pending. Inspect publication before preparing a new preview.", RetryAdvice.AFTER_CORRECTION)
    if error is SkillImportConflict.STALE_PREVIEW:
        raise operation_rejected(error.value, "Read the source and publication again with read_skill_source.", RetryAdvice.AFTER_CORRECTION)
    if error in (
        SkillSourceReadFailure.UPSTREAM_RATE_LIMITED, SkillSourceReadFailure.UPSTREAM_TIMED_OUT, SkillSourceReadFailure.SOURCE_UNAVAILABLE,
    ):
        raise operation_rejected(error.value, "Source temporarily unavailable. Wait before trying again.", RetryAdvice.AFTER_BACKOFF)
    raise operation_rejected(
        error.value, "Check source configuration, access and skill files in the administrator GUI.", RetryAdvice.AFTER_CORRECTION,
    )


def _reject_unverified() -> Never:
    operation_rejected_before_work()
    raise operation_rejected(
        "verified_administrator_required", "Sign in with a verified administrator account to manage skill sources.",
        RetryAdvice.AFTER_PERMISSION_CHANGE,
    )


@dataclass(frozen=True, slots=True)
class SkillSourceOperations:
    access: AdministratorAccess
    sources: SkillSourceConfigurationStore
    snapshots: SkillSnapshotStore
    open_reader: OpenSkillReader
    deletion: SkillSourceDeletion
    setup: SkillSourceSetup
    workspace_origin: str

    def require(self, principal: AdministratorPrincipal) -> None:
        self.access.require(principal)
        if not current_administrator_is_verified():
            _reject_unverified()

    def setup_owner(self, principal: AdministratorPrincipal) -> str:
        self.access.require(principal)
        owner = current_skill_setup_owner()
        if owner is False:
            _reject_unverified()
        return owner

    async def page(self, principal: AdministratorPrincipal, offset: int, limit: int) -> SkillSourcePage:
        self.require(principal)
        sources = await self.sources.list_sources()
        if isinstance(sources, SkillSourceConfigurationFailure):
            reject_skill_failure(sources)
        return SkillSourcePage(
            items=tuple(
                SkillSourceIdentity(id=item.id, name=item.source.name, type=item.source.type, configuration_version=item.configuration_version)
                for item in sources[offset:offset + limit]
            ),
            total=len(sources),
        )

    async def read(self, principal: AdministratorPrincipal, source_id: UUID) -> SkillSourceReport:
        self.require(principal)
        source = await self.sources.get(source_id)
        if isinstance(source, SkillSourceConfigurationFailure):
            reject_skill_failure(source)
        state = await self.snapshots.read_source_state(str(source_id))
        if state is None:
            reject_skill_failure(SkillImportConflict.SOURCE_NOT_FOUND)
        if isinstance(state, SkillImportConflict):
            reject_skill_failure(state)
        if state.baseline.configuration_version != source.configuration_version:
            reject_skill_failure(SkillImportConflict.STALE_PREVIEW)
        return SkillSourceReport(source=SkillSourceResponse.from_configured(source), sync=SkillSyncStatusResponse.from_state(state))

    async def preview(self, principal: AdministratorPrincipal, source_id: UUID, version: int) -> SkillSyncPreviewResponse:
        self.require(principal)
        async with self.open_reader() as reader:
            result = await SkillSync(reader, self.snapshots).prepare(str(source_id), version)
        if result is SkillImportConflict.STORAGE_UNAVAILABLE:
            raise operation_rejected(
                result.value, "A preview may have replaced the pending candidate. Do not automatically retry.",
                RetryAdvice.INSPECT_BEFORE_RETRY,
            )
        if isinstance(result, SkillImportConflict | SkillSourceReadFailure):
            reject_skill_failure(result)
        return SkillSyncPreviewResponse.from_preview(result, datetime.now(UTC))
