from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.connectors.sdk.managed.ports import ManagedConnectorNotFound, ManagedPermissionTargetReader
from umbod.core.identity.sdk import managed_id_from_permission_id, sdk_permission_id
from umbod.core.permissions.domain import (
    AssignableCapabilityPermissionTarget,
    AssignableConnectorPermissionTarget,
    AssignablePermissionTargets,
    ConnectorCapabilityRef,
    DirectOnlyConnectorTarget,
)


class SdkPermissionCatalog:
    def __init__(self, targets: ManagedPermissionTargetReader) -> None:
        self._targets = targets

    async def has_connector(self, connector_id: str) -> bool:
        return bool(await self._identities(connector_id))

    async def has_capability(self, capability: ConnectorCapabilityRef) -> bool:
        identity = capability.capability_kind, capability.capability_key
        return identity in await self._identities(capability.connector_id)

    async def list_assignable_targets(self) -> AssignablePermissionTargets:
        connectors: list[AssignableConnectorPermissionTarget] = []
        capabilities: list[AssignableCapabilityPermissionTarget] = []
        for target in await self._targets.list_permission_targets():
            connector_id = sdk_permission_id(target.connector_id)
            connector = DirectOnlyConnectorTarget if target.capabilities.direct_only else AssignableConnectorPermissionTarget
            connectors.append(connector(connector_id, target.name))
            capabilities.extend(
                AssignableCapabilityPermissionTarget(
                    connector_id, entry.kind, entry.key, entry.name, description=entry.description,
                )
                for entry in target.capabilities.entries
            )
        return AssignablePermissionTargets(tuple(connectors), tuple(capabilities))

    async def _identities(self, permission_id: str) -> frozenset[tuple[CapabilityKind, str]]:
        try:
            connector_id = managed_id_from_permission_id(permission_id)
        except ValueError:
            return frozenset()
        try:
            return (await self._targets.read_permission_target(connector_id)).capabilities.identities
        except ManagedConnectorNotFound:
            return frozenset()
