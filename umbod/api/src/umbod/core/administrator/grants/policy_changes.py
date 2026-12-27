from dataclasses import dataclass

from umbod.core.filesystem.namespaces import (
    NamespaceGroupAccessChange,
    NamespaceGroupAccessPatcher,
    NamespaceGroupAccessResult,
)
from umbod.core.groups.models import GroupInstance
from umbod.core.permissions.domain import (
    ConnectorPermissionPatch,
    ConnectorPermissionPatchResult,
)
from umbod.core.permissions.ports import ExistingGroupPermissionPatcher
from umbod.core.skills.grants import SkillAction, SkillResource

from ..access import AdministratorAccess
from ..connector_configuration.models import AdministratorPrincipal
from .assignments import AdministratorGrantWriteResult, GroupGrantAssignment
from .changes import AdministratorGrantChanges
from .patches import GroupGrantPatchRequest, NamespaceGrantPatch, SkillGrantPatch


type PatchResult = AdministratorGrantWriteResult | ConnectorPermissionPatchResult | NamespaceGroupAccessResult


class AdministratorGrantPolicyChanges:
    def __init__(
        self,
        access: AdministratorAccess,
        connectors: ExistingGroupPermissionPatcher,
        namespaces: NamespaceGroupAccessPatcher,
    ) -> None:
        self._access = access
        self._connectors = connectors
        self._namespaces = namespaces

    async def patch_connector_permissions(
        self,
        principal: AdministratorPrincipal,
        group: GroupInstance,
        patch: ConnectorPermissionPatch,
    ) -> ConnectorPermissionPatchResult:
        self._access.require(principal)
        return await self._connectors.patch_existing_group(group, patch)

    async def set_namespace_access(
        self,
        principal: AdministratorPrincipal,
        group: GroupInstance,
        command: NamespaceGroupAccessChange,
    ) -> NamespaceGroupAccessResult:
        self._access.require(principal)
        return await self._namespaces.patch_group_access(group, command)


@dataclass(frozen=True, slots=True)
class GroupGrantOperations:
    skills: AdministratorGrantChanges
    policies: AdministratorGrantPolicyChanges

    async def apply(self, principal: AdministratorPrincipal, group: GroupInstance, patch: GroupGrantPatchRequest) -> PatchResult:
        if isinstance(patch, SkillGrantPatch):
            resource = SkillResource(
                kind=patch.resource.kind, source_id=patch.resource.source_id, name=patch.resource.name,
            )
            assignment = GroupGrantAssignment[SkillResource, SkillAction](resource=resource, action=patch.action)
            change = self.skills.grant if patch.operation == "grant" else self.skills.revoke
            return await change(principal, group, assignment)
        if isinstance(patch, NamespaceGrantPatch):
            command = NamespaceGroupAccessChange(
                namespace_id=patch.resource.namespace_id, expected_revision=patch.expected_revision, access=patch.access,
            )
            return await self.policies.set_namespace_access(principal, group, command)
        return await self.policies.patch_connector_permissions(principal, group, patch.permissions())
