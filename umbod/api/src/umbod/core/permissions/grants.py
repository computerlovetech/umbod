from typing import Literal, NewType

from pydantic import JsonValue

from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.group_grants import GrantResource, GroupGrant, GroupGrantReader
from umbod.core.permissions.domain import ConnectorCapabilityRef, GroupPermissionSet


ConnectorId = NewType("ConnectorId", str)
CapabilityKey = NewType("CapabilityKey", str)
ConnectorGrantAction = Literal["access", "use"]


class ConnectorResource(GrantResource):
    kind: Literal["connector"]
    connector_id: ConnectorId

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {"connector_id": self.connector_id}


class ConnectorCapabilityResource(GrantResource):
    kind: Literal["connector_capability"]
    connector_id: ConnectorId
    capability_kind: CapabilityKind
    capability_key: CapabilityKey

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {
            "connector_id": self.connector_id,
            "capability_kind": self.capability_kind,
            "capability_key": self.capability_key,
        }


ConnectorGrantResource = ConnectorResource | ConnectorCapabilityResource
ConnectorGroupGrant = GroupGrant[ConnectorGrantResource, ConnectorGrantAction]
ConnectorGroupGrantReader = GroupGrantReader[ConnectorGrantResource, ConnectorGrantAction]


def permission_set_from_grants(
    group_id: str, grants: tuple[ConnectorGroupGrant, ...]
) -> GroupPermissionSet:
    return GroupPermissionSet(
        group_id=group_id,
        connector_ids=tuple(
            grant.resource.connector_id
            for grant in grants
            if isinstance(grant.resource, ConnectorResource)
        ),
        capabilities=tuple(
            ConnectorCapabilityRef(
                connector_id=grant.resource.connector_id,
                capability_kind=grant.resource.capability_kind,
                capability_key=grant.resource.capability_key,
            )
            for grant in grants
            if isinstance(grant.resource, ConnectorCapabilityResource)
        ),
    )
