from typing import Literal

from pydantic import Field

from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.grants.assignments import AdministratorGrantWriteFailure, GrantSelection, GroupGrantAssignments
from umbod.core.administrator.grants.patches import GroupGrantPatchRequest, NamespaceGrantPatch, SkillGrantPatch
from umbod.core.administrator.grants.policy_changes import GroupGrantOperations
from umbod.core.administrator.grants.ports import AdministratorGrantSnapshotReader
from umbod.core.groups.models import GroupInstance, GroupInstanceId, GroupNotFound
from umbod.core.responses import RetryAdvice
from umbod.core.system_settings.group_exposure import GroupExposureService, GroupProviderChange
from umbod.core.system_settings.provider_exposure import ExposureRejection
from umbod.core.tool_exposure import CONFIGURABLE_INTERNAL_PROVIDERS
from umbod.mcp.administrator.principal import current_administrator_is_verified
from umbod.mcp.responses.progress import operation_rejected_before_work
from umbod.mcp.tools.errors import BuiltinToolRejected, operation_rejected


class InternalExposurePatch(GroupProviderChange):
    operation: Literal["set_internal_exposure"] = Field(
        description="Use the revision from read_internal_tool_exposure. Use inherit to remove only this group's override."
    )
    provider_key: str = Field(
        description="Internal key corresponding to the inspected provider name.",
        json_schema_extra={"enum": [
            item.key for item in CONFIGURABLE_INTERNAL_PROVIDERS.values() if item.group_overrides
        ]},
    )


AdministratorGrantPatch = GroupGrantPatchRequest | InternalExposurePatch


class RegisteredGroupGrants(GroupGrantAssignments):
    instance_id: GroupInstanceId


def _exposure_rejection(outcome: ExposureRejection) -> BuiltinToolRejected:
    if outcome.code == "group_instance_changed":
        return _rejection(outcome.code)
    if outcome.code != "storage_unavailable":
        operation_rejected_before_work()
    return operation_rejected(
        outcome.code, f"{outcome.message}. Check read_internal_tool_exposure before retrying.",
        RetryAdvice.INSPECT_BEFORE_RETRY,
    )


def _rejection(code: str) -> BuiltinToolRejected:
    if code in {"storage_unavailable", "filesystem_policy_unavailable"}:
        return operation_rejected(
            code, "Grant storage or policy is unavailable. Inspect read_group_grants before retrying.",
            RetryAdvice.INSPECT_BEFORE_RETRY,
        )
    operation_rejected_before_work()
    match code:
        case "group_instance_changed":
            message = "The registration changed or no longer exists. Review read_group_grants before editing this group."
        case "filesystem_policy_stale" | "filesystem_policy_conflict":
            message = "Review the current namespace access and policy revision with list_namespaces."
        case "tool_exposure_revision_conflict":
            message = "Review the connector exposure policy and obtain its current revision before retrying."
        case "direct_tools_required":
            message = "This connector requires direct tools. Use direct or inherit for its exposure."
        case "skill_not_published" | "publication_not_current":
            message = "Check the skill's publication, source ID and exact name before retrying."
        case _:
            message = "Review list_permission_targets and the exact grant and exposure keys before retrying."
    return operation_rejected(code, message, RetryAdvice.AFTER_CORRECTION)


class AdministratorGrantOperations:
    def __init__(
        self,
        access: AdministratorAccess,
        grant_reader: AdministratorGrantSnapshotReader,
        exposure: GroupExposureService,
        changes: GroupGrantOperations,
    ) -> None:
        self._access = access
        self._reader = grant_reader
        self._exposure = exposure
        self._changes = changes

    async def read(
        self, principal: AdministratorPrincipal, group_id: str, selection: GrantSelection,
    ) -> RegisteredGroupGrants:
        self._access.require(principal)
        snapshot = await self._reader.read_group_grant_snapshot(group_id, selection)
        if isinstance(snapshot.group, GroupNotFound):
            raise operation_rejected(
                "group_not_found", "Group not found. Check list_groups or explicitly register a new group with create_group.", RetryAdvice.AFTER_CORRECTION,
            )
        return RegisteredGroupGrants(
            group_id=snapshot.assignments.group_id,
            instance_id=snapshot.group.instance_id,
            resource_kind=snapshot.assignments.resource_kind,
            grants=snapshot.assignments.grants,
        )

    async def patch(self, principal: AdministratorPrincipal, group: GroupInstance, patch: AdministratorGrantPatch) -> None:
        self._access.require(principal)
        if isinstance(patch, (SkillGrantPatch, NamespaceGrantPatch)) and not current_administrator_is_verified():
            operation_rejected_before_work()
            raise operation_rejected(
                "verified_administrator_required", "Sign in with a verified administrator account to change these grants.",
                RetryAdvice.AFTER_CORRECTION,
            )
        if isinstance(patch, InternalExposurePatch):
            outcome = await self._exposure.patch(principal, group, patch)
            if isinstance(outcome, ExposureRejection):
                raise _exposure_rejection(outcome)
            return
        result = await self._changes.apply(principal, group, patch)
        if result is AdministratorGrantWriteFailure.GROUP_NOT_FOUND:
            raise _rejection("group_instance_changed")
        if result != "applied":
            raise _rejection(result.value)
