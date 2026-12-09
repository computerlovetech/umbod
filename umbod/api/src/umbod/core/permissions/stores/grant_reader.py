from umbod.core.groups.models import GroupInstance, GroupInstanceId
from umbod.core.groups.stores.reads import RegisteredGroupRead, read_group_instance
from umbod.core.permissions.grants import (
    CapabilityKey,
    ConnectorCapabilityResource,
    ConnectorGroupGrant,
    ConnectorGroupGrantReader,
    ConnectorId,
    ConnectorResource,
)
from umbod.core.persistence.ports import ReadSession
from umbod.core.persistence.query import Table

from .reads import read_connector_capabilities, read_connector_ids
from .schema import (
    CAPABILITY_PERMISSION_TABLE,
    CONNECTOR_PERMISSION_TABLE,
    GroupCapabilityPermissionKey,
    GroupCapabilityPermissionRecord,
    GroupConnectorPermissionKey,
    GroupConnectorPermissionRecord,
)


def connector_grant_reader(group_read: RegisteredGroupRead) -> ConnectorGroupGrantReader:
    return _LegacyConnectorGroupGrantReader(
        group_read.session, group_read.group, CONNECTOR_PERMISSION_TABLE, CAPABILITY_PERMISSION_TABLE
    )


async def resolve_connector_group_grant_reader(
    session: ReadSession,
    group: GroupInstance,
    connector_permissions: Table[GroupConnectorPermissionRecord, GroupConnectorPermissionKey],
    capability_permissions: Table[GroupCapabilityPermissionRecord, GroupCapabilityPermissionKey],
) -> ConnectorGroupGrantReader | None:
    current = await read_group_instance(session, group.group_id)
    if current != group:
        return None
    return _LegacyConnectorGroupGrantReader(
        session, group, connector_permissions, capability_permissions
    )


class _LegacyConnectorGroupGrantReader(ConnectorGroupGrantReader):
    def __init__(
        self,
        session: ReadSession,
        current_group: GroupInstance,
        connector_permissions: Table[GroupConnectorPermissionRecord, GroupConnectorPermissionKey],
        capability_permissions: Table[GroupCapabilityPermissionRecord, GroupCapabilityPermissionKey],
    ) -> None:
        self._session = session
        self._current_group = current_group
        self._connector_permissions = connector_permissions
        self._capability_permissions = capability_permissions

    async def list_for_group(self, instance_id: GroupInstanceId) -> tuple[ConnectorGroupGrant, ...]:
        if instance_id != self._current_group.instance_id:
            return ()
        group_id = self._current_group.group_id
        connector_ids = await read_connector_ids(self._session, self._connector_permissions, group_id)
        capabilities = await read_connector_capabilities(
            self._session, self._capability_permissions, group_id
        )
        return (
            *(
                ConnectorGroupGrant(
                    group_instance_id=instance_id,
                    resource=ConnectorResource(
                        kind="connector", connector_id=ConnectorId(connector_id)
                    ),
                    action="access",
                )
                for connector_id in connector_ids
            ),
            *(
                ConnectorGroupGrant(
                    group_instance_id=instance_id,
                    resource=ConnectorCapabilityResource(
                        kind="connector_capability",
                        connector_id=ConnectorId(capability.connector_id),
                        capability_kind=capability.capability_kind,
                        capability_key=CapabilityKey(capability.capability_key),
                    ),
                    action="use",
                )
                for capability in capabilities
            ),
        )
