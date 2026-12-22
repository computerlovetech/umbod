from dataclasses import dataclass

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.identity_directory import GroupPage, ObservedGroupSearch, ObservedGroupSearchService
from umbod.core.responses import RetryAdvice, ToolArgumentIssue, ToolErrorDetails
from umbod.core.system_settings.provider_group_mappings import (
    EffectiveProviderGroupMappings,
    InvalidProviderGroupMappingsEdit,
    ProviderGroupMappingsChange,
    ProviderGroupMappingsRevisionConflict,
    ProviderGroupMappingsService,
    ProviderGroupMappingsUpdateResult,
    UnregisteredMappingGroups,
)
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected


def mapping_conflict() -> BuiltinToolRejected:
    return operation_rejected(
        "provider_group_mappings_revision_conflict",
        "The mappings changed. Review read_provider_group_mappings and use the latest revision for a new request.",
        RetryAdvice.AFTER_CORRECTION,
    )


def _invalid_pairs(error: UnregisteredMappingGroups | InvalidProviderGroupMappingsEdit) -> BuiltinToolRejected:
    if isinstance(error, UnregisteredMappingGroups):
        code = reason = "unregistered_group"
        correction = "Use an exact registered group ID from list_groups."
        suffix = ".group_id"
    else:
        code = "invalid_provider_group_mappings_edit"
        reason = error.reason
        correction = "This pair is already mapped." if reason == "already_mapped" else "This pair is not mapped."
        suffix = ""
    message = f"{correction} Review read_provider_group_mappings before retrying."
    issues = tuple(
        ToolArgumentIssue(
            field=f"request.change.{error.field}.{index}{suffix}", reason=reason, correction=correction,
        )
        for index in error.indexes[:8]
    )
    return BuiltinToolRejected(
        message, details=ToolErrorDetails(code=code, message=message, issues=issues), retry=RetryAdvice.AFTER_CORRECTION,
    )


def _snapshot(result: ProviderGroupMappingsUpdateResult) -> EffectiveProviderGroupMappings:
    if isinstance(result, EffectiveProviderGroupMappings):
        return result
    operation_rejected_before_work()
    if isinstance(result, ProviderGroupMappingsRevisionConflict):
        raise mapping_conflict()
    raise _invalid_pairs(result)


@dataclass(frozen=True, slots=True)
class AdministratorProviderGroupMappings:
    access: AdministratorAccess
    directory: ObservedGroupSearchService
    settings: ProviderGroupMappingsService

    async def search(self, principal: AdministratorPrincipal, search: ObservedGroupSearch) -> GroupPage:
        self.access.require(principal)
        return await self.directory.search(search)

    async def read(self, principal: AdministratorPrincipal) -> EffectiveProviderGroupMappings:
        self.access.require(principal)
        return await self.settings.get("administrator")

    async def change(
        self, principal: AdministratorPrincipal, command: ProviderGroupMappingsChange,
    ) -> EffectiveProviderGroupMappings:
        self.access.require(principal)
        return _snapshot(await self.settings.update("administrator", command))
