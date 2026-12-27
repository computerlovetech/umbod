from collections.abc import Iterable

from umbod.core.administrator.grants.assignments import GroupGrantAssignments
from umbod.core.permissions.domain import (
    CapabilityPermissionUpdate,
    ConnectorCapabilityRef,
    ConnectorPermissionUpdate,
    GroupPermissionSet,
    UpdateGroupPermissionsRequest,
)


def connector_permissions_from_assignments(payload: object) -> GroupPermissionSet:
    assignments = GroupGrantAssignments.model_validate(payload)
    return GroupPermissionSet(
        group_id=assignments.group_id,
        connector_ids=tuple(
            resource.connector_id
            for grant in assignments.grants
            if (resource := grant.resource).kind == "connector"
        ),
        capabilities=tuple(
            ConnectorCapabilityRef(
                connector_id=resource.connector_id,
                capability_kind=resource.capability_kind,
                capability_key=resource.capability_key,
            )
            for grant in assignments.grants
            if (resource := grant.resource).kind == "connector_capability"
        ),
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
