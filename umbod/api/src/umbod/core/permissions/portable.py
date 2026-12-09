from umbod.core.connectors.portable.managed.ports import ManagedConnectorNotFound, ManagedPermissionTargetReader
from umbod.core.identity.portable import managed_id_from_permission_id, portable_permission_id
from umbod.core.permissions.domain import (
    AssignableCapabilityPermissionTarget,
    AssignableConnectorPermissionTarget,
    AssignablePermissionTargets,
    ConnectorCapabilityRef,
    ConnectorToolRef,
)


class PortablePermissionCatalog:
    def __init__(self, targets: ManagedPermissionTargetReader) -> None:
        self._targets = targets

    async def has_connector(self, connector_id: str) -> bool:
        return bool(await self._tool_keys(connector_id))

    async def has_capability(self, capability: ConnectorCapabilityRef) -> bool:
        return capability.capability_kind == "tool" and capability.capability_key in await self._tool_keys(
            capability.connector_id
        )

    async def has_tool(self, tool: ConnectorToolRef) -> bool:
        return await self.has_capability(tool.as_capability())

    async def list_assignable_targets(self) -> AssignablePermissionTargets:
        connectors: list[AssignableConnectorPermissionTarget] = []
        tools: list[AssignableCapabilityPermissionTarget] = []
        for target in await self._targets.list_permission_targets():
            if not target.tools:
                continue
            connector_id = portable_permission_id(target.connector_id)
            connectors.append(AssignableConnectorPermissionTarget(connector_id, target.name))
            tools.extend(
                AssignableCapabilityPermissionTarget(
                    connector_id, "tool", tool.operation_name, tool.operation_name,
                    description=tool.description,
                )
                for tool in target.tools
            )
        return AssignablePermissionTargets(tuple(connectors), tuple(tools))

    async def _tool_keys(self, permission_id: str) -> tuple[str, ...]:
        try:
            connector_id = managed_id_from_permission_id(permission_id)
        except ValueError:
            return ()
        try:
            return (await self._targets.read_permission_target(connector_id)).tool_keys
        except ManagedConnectorNotFound:
            return ()
