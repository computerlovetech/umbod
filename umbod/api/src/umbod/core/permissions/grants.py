from typing import Literal, NewType

from pydantic import JsonValue

from umbod.core.capabilities.domain import CapabilityKind
from umbod.core.group_grants import GrantResource, GroupGrant, GroupGrantReader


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
