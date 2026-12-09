from typing import Literal
from uuid import UUID

from pydantic import JsonValue

from umbod.core.group_grants import GrantResource, GroupGrant

from .models import NodeId


class FilesystemNodeResource(GrantResource):
    kind: Literal["filesystem_node"]
    node_id: NodeId
    issuer: str
    scope: Literal["node_only", "recursive"]

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {
            "node_id": str(self.node_id),
            "issuer": self.issuer,
            "scope": self.scope,
        }


class FilesystemNamespaceResource(GrantResource):
    kind: Literal["filesystem_namespace"]
    namespace_id: UUID
    root_node_id: NodeId
    issuer: str
    scope: Literal["recursive"]

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {
            "namespace_id": str(self.namespace_id),
            "root_node_id": str(self.root_node_id),
            "issuer": self.issuer,
            "scope": self.scope,
        }


FilesystemGrantAction = Literal["discover", "read", "write", "delete", "share"]
FilesystemNodeGroupGrant = GroupGrant[FilesystemNodeResource, FilesystemGrantAction]
FilesystemNamespaceGroupGrant = GroupGrant[
    FilesystemNamespaceResource, FilesystemGrantAction
]
