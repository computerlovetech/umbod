from dataclasses import dataclass

from umbod.core.filesystem.namespaces import (
    NamespaceGroupAccessChange,
    NamespaceGroupAccessPatcher,
    NamespaceGroupAccessResult,
)
from umbod.core.groups.models import GroupInstance
from umbod.core.permissions.domain import ConnectorPermissionPatchResult
from umbod.core.permissions.ports import ExistingGroupPermissionPatcher
from umbod.core.skills.grants import SkillGrantService, SkillRef

from ..access import AdministratorAccess
from ..connector_configuration.models import AdministratorPrincipal
from .assignments import AdministratorGrantWriteFailure, AdministratorGrantWriteResult
from .patches import GroupGrantPatchRequest, NamespaceGrantPatch, SkillGrantPatch


type PatchResult = AdministratorGrantWriteResult | ConnectorPermissionPatchResult | NamespaceGroupAccessResult


@dataclass(frozen=True, slots=True)
class GroupGrantOperations:
    access: AdministratorAccess
    skills: SkillGrantService
    connectors: ExistingGroupPermissionPatcher
    namespaces: NamespaceGroupAccessPatcher

    async def apply(
        self, principal: AdministratorPrincipal, group: GroupInstance, patch: GroupGrantPatchRequest
    ) -> PatchResult:
        self.access.require(principal)
        if isinstance(patch, SkillGrantPatch):
            if patch.resource.kind != "skill":
                return AdministratorGrantWriteFailure.UNSUPPORTED_RESOURCE_KIND
            validated = SkillGrantPatch(
                operation=patch.operation, resource=patch.resource, action=patch.action
            )
            skill = SkillRef(source_id=validated.resource.source_id, name=validated.resource.name)
            change = self.skills.grant if validated.operation == "grant" else self.skills.revoke
            result = await change(group, skill)
            return "applied" if result is True else AdministratorGrantWriteFailure(result.value)
        if isinstance(patch, NamespaceGrantPatch):
            command = NamespaceGroupAccessChange(
                namespace_id=patch.resource.namespace_id,
                expected_revision=patch.expected_revision,
                access=patch.access,
            )
            return await self.namespaces.patch_group_access(group, command)
        return await self.connectors.patch_existing_group(group, patch.permissions())
