from collections.abc import Iterable

from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionUpdate,
    UpdateGroupPermissionsRequest,
)


def permission_grants(
    group_id: str,
    connector_ids: Iterable[str],
    capabilities: Iterable[ConnectorCapabilityRef],
) -> UpdateGroupPermissionsRequest:
    return UpdateGroupPermissionsRequest(
        group_id=group_id,
        connectors=tuple(ConnectorPermissionUpdate(connector_id, "enabled") for connector_id in connector_ids),
        capabilities=tuple(CapabilityPermissionUpdate(capability, "enabled") for capability in capabilities),
    )
