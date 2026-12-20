import json
from dataclasses import dataclass

from mcp.types import InputRequiredResult
from pydantic import ConfigDict

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.identity_directory import GroupPage, ObservedGroupSearch, ObservedGroupSearchService
from umbod.core.responses import RetryAdvice, ToolArgumentIssue, ToolErrorDetails
from umbod.core.system_settings import SettingsSource
from umbod.core.system_settings.provider_group_mappings import (
    EffectiveProviderGroupMappings,
    InvalidProviderGroupMappingsEdit,
    ProviderGroupMappingsChange,
    ProviderGroupMappingsRevisionConflict,
    ProviderGroupMappingsService,
    ProviderGroupMappingsUpdateResult,
    ResetProviderGroupMappings,
    UnregisteredMappingGroups,
)
from umbod.mcp.elicitation import ConfirmationOperation
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected
from umbod.proxies import Model

from .confirmation import AdministratorConfirmation


_RESET = ConfirmationOperation(
    tool_name="admin_apply",
    purpose="admin_reset_provider_group_mappings:v1",
    request_key="admin_reset_provider_group_mappings_approval",
    nonce_prefix="admin-reset-provider-group-mappings",
)


class _ResetReview(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    command: ResetProviderGroupMappings
    override: EffectiveProviderGroupMappings

    def prompt(self) -> str:
        pairs = json.dumps(self.override.model_dump(mode="json")["mappings"], ensure_ascii=True)
        return (
            f"Permanently delete the stored provider group mappings override (revision {self.override.revision})? "
            "This restores the empty built-in default. Users may lose ordinary access through these mappings. "
            "Groups and grants are not deleted and administrator membership is unchanged. "
            f"Affected pairs ({len(self.override.mappings)}): {pairs}"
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
        raise operation_rejected(
            "provider_group_mappings_revision_conflict",
            "The mappings changed. Review read_provider_group_mappings and use the latest revision for a new request.",
            RetryAdvice.AFTER_CORRECTION,
        )
    raise _invalid_pairs(result)


@dataclass(frozen=True, slots=True)
class AdministratorProviderGroupMappings:
    access: AdministratorAccess
    directory: ObservedGroupSearchService
    settings: ProviderGroupMappingsService
    confirmation: AdministratorConfirmation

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

    async def reset(
        self, principal: AdministratorPrincipal, command: ResetProviderGroupMappings,
    ) -> EffectiveProviderGroupMappings | InputRequiredResult:
        self.access.require(principal)
        operation_rejected_before_work()
        target = _snapshot(await self.settings.prepare_reset("administrator", command))
        if target.source == SettingsSource.BUILT_IN_DEFAULT:
            return target
        review = _ResetReview(command=command, override=target)
        decision = await self.confirmation.require(
            principal, review, operation=_RESET, prompt=review.prompt(), error_prefix="provider_group_mappings_reset",
            denial="Reset not approved. Review read_provider_group_mappings and obtain fresh explicit human approval.",
            unavailable="Reset requires a direct call with MCP elicitation. Review read_provider_group_mappings first.",
        )
        if isinstance(decision, InputRequiredResult):
            return decision
        return _snapshot(await self.settings.update("administrator", command))
