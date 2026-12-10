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

from .connector_configuration import AdministratorPrincipal
from .operations import AdministratorAccess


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
