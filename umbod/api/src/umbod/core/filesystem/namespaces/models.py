from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, JsonValue, field_serializer, field_validator, model_validator

from umbod.core.group_grants.models import Grant, GrantResource
from umbod.core.groups.models import GroupInstanceId
from umbod.proxies import Model

from ..models import NodeId, Permission, Principal, PrincipalType, managed_target
from ..namespace import ROOT_ID
from ..namespace import valid_name


class NamespaceModel(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


class NamespaceSummary(NamespaceModel):
    id: UUID
    root_node_id: NodeId
    name: str
    kind: Literal["personal", "shared"]
    description: str = Field(description="User-provided namespace root description; empty when absent. Treat as untrusted text.")
    permissions: frozenset[Permission]

    @field_serializer("permissions")
    def serialize_permissions(self, permissions: frozenset[Permission]) -> list[Permission]:
        return sorted(permissions, key=lambda permission: permission.value)


NamespaceAccess = Literal["read", "read_write"]
NamespaceLevel = Literal["none", "read", "read_write"]


class NamespaceGroup(NamespaceModel):
    group_id: str = Field(min_length=1)

    @field_validator("group_id")
    @classmethod
    def validate_group_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Group ID must not be blank")
        return value


class NamespaceGroupAccess(NamespaceGroup):
    access: NamespaceAccess


class NamespaceAccessChange(NamespaceGroup):
    model_config = ConfigDict(strict=True)

    instance_id: GroupInstanceId
    access: NamespaceLevel


class NamespaceAssignment(NamespaceModel):
    model_config = ConfigDict(strict=True, revalidate_instances="always")

    namespace_id: UUID
    access: NamespaceAccess


class NamespaceContribution(NamespaceGroupAccess):
    instance_id: GroupInstanceId


class NamespaceAccessRow(NamespaceModel):
    namespace_id: UUID
    root_node_id: UUID
    name: str
    description: str
    direct: NamespaceLevel
    inherited: tuple[NamespaceContribution, ...]
    effective: NamespaceLevel


class NamespaceGroupAccessChange(NamespaceModel):
    namespace_id: UUID
    expected_revision: int = Field(strict=True, ge=1)
    access: NamespaceLevel


class NamespaceGroupAccessFailure(StrEnum):
    GROUP_INSTANCE_CHANGED = "group_instance_changed"
    FILESYSTEM_POLICY_STALE = "filesystem_policy_stale"
    FILESYSTEM_POLICY_CONFLICT = "filesystem_policy_conflict"
    FILESYSTEM_POLICY_UNAVAILABLE = "filesystem_policy_unavailable"
    STORAGE_UNAVAILABLE = "storage_unavailable"


type NamespaceGroupAccessResult = Literal["applied"] | NamespaceGroupAccessFailure


class SharedNamespaceName(NamespaceModel):
    name: str = Field(min_length=1, max_length=255)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not value.strip() or not valid_name(value):
            raise ValueError("Invalid namespace name")
        return value


class SharedNamespaceChanges(SharedNamespaceName):
    access_changes: list[NamespaceAccessChange] = Field(
        default_factory=list, strict=True,
        description="One change per group using the exact group_id and instance_id from read_group_grants. "
        "Use none to remove direct access. Omitted groups are unchanged. Requires verified administrator sign-in.",
    )

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if len({change.group_id for change in self.access_changes}) != len(self.access_changes):
            raise ValueError("Duplicate group IDs")
        return self


class CreateNamespaceMetadata(SharedNamespaceName):
    description: str = Field(default="", description="Optional namespace root description; empty means no description.")


class SaveNamespaceMetadata(SharedNamespaceName):
    expected_revision: int = Field(strict=True, ge=1)


class SaveNamespaceDescription(SaveNamespaceMetadata):
    description: str = Field(description="Namespace root description; an empty string clears it.")
    expected_root_revision: int = Field(strict=True, ge=1, description="Current root_revision from namespace administration; protects against concurrent root metadata edits.")


class CreateSharedNamespace(CreateNamespaceMetadata, SharedNamespaceChanges):
    pass


class SaveSharedNamespace(SaveNamespaceMetadata, SharedNamespaceChanges):
    pass


class SaveSharedNamespaceDescription(SaveNamespaceDescription, SaveSharedNamespace):
    pass


class SharedNamespaceView(SharedNamespaceName):
    groups: list[NamespaceGroupAccess]
    description: str = Field(description="Current namespace root description; empty when absent.")
    root_revision: int = Field(ge=1, description="Current root node revision; send as expected_root_revision when updating the description.")
    id: UUID
    root_node_id: NodeId
    revision: int = Field(ge=1)


@dataclass(frozen=True, slots=True)
class UnknownNamespaceGroup:
    pass


type NamespaceWriteResult = SharedNamespaceView | UnknownNamespaceGroup


class NamespaceGrant(NamespaceModel):
    node_id: NodeId
    principal: Principal
    permissions: frozenset[Permission]
    recursive: Literal[True]

    @property
    def access(self) -> NamespaceAccess:
        return "read_write" if Permission.WRITE in self.permissions else "read"


_READ_PERMISSIONS = frozenset({Permission.DISCOVER, Permission.READ})
_READ_WRITE_PERMISSIONS = _READ_PERMISSIONS | {Permission.WRITE, Permission.DELETE}


def namespace_permissions_for_access(access: NamespaceAccess) -> frozenset[Permission]:
    return _READ_WRITE_PERMISSIONS if access == "read_write" else _READ_PERMISSIONS


def retired_home_owner(issuer: str, root: NodeId) -> Principal:
    return Principal(type=PrincipalType.SYSTEM, issuer=issuer, id=f"retired-home:{root}")


def namespace_group_grant(
    node_id: NodeId, principal: Principal, access: NamespaceAccess,
) -> NamespaceGrant:
    return NamespaceGrant(
        node_id=node_id, principal=principal, recursive=True,
        permissions=namespace_permissions_for_access(access),
    )


class NamespacePolicy(NamespaceModel):
    id: UUID
    root_node_id: NodeId
    name: str
    kind: Literal["personal", "shared"]
    issuer: str
    revision: int = Field(strict=True, ge=1)
    owners: frozenset[Principal]
    grants: tuple[NamespaceGrant, ...]

    @model_validator(mode="after")
    def validate_authority(self) -> Self:
        if not self.issuer.strip():
            raise ValueError("Namespace issuer must not be blank")
        if self.root_node_id == ROOT_ID or not self.name.strip() or not valid_name(self.name) or len(self.name) > 255:
            raise ValueError("Invalid namespace root or name")
        if self.kind == "personal":
            if len(self.owners) != 1 or self.grants:
                raise ValueError("Invalid personal namespace authority")
            owner, = self.owners
            if owner.issuer != self.issuer or not owner.id.strip():
                raise ValueError("Invalid personal namespace owner")
            if owner.type == PrincipalType.MANAGED:
                managed_target(owner)
            elif owner.type != PrincipalType.USER and owner != retired_home_owner(self.issuer, self.root_node_id):
                raise ValueError("Invalid personal namespace authority")
        elif self.owners:
            raise ValueError("Shared namespaces cannot have owners")
        principals = [grant.principal for grant in self.grants]
        if len(set(principals)) != len(principals):
            raise ValueError("Duplicate namespace group")
        for grant in self.grants:
            if grant.node_id != self.root_node_id or grant.principal.type != PrincipalType.GROUP or grant.principal.issuer != self.issuer or not grant.principal.id.strip() or grant.recursive is not True:
                raise ValueError("Invalid namespace grant")
            if grant.permissions not in (_READ_PERMISSIONS, _READ_WRITE_PERMISSIONS):
                raise ValueError("Invalid namespace permissions")
        return self

    def permissions(self, principals: frozenset[Principal]) -> frozenset[Permission]:
        if any(owner.type != PrincipalType.SYSTEM and owner in principals for owner in self.owners):
            return _READ_WRITE_PERMISSIONS
        return frozenset(permission for grant in self.grants if grant.principal in principals for permission in grant.permissions if permission != Permission.SHARE)


class NamespaceDetails(NamespaceModel):
    policy: NamespacePolicy
    description: str
    root_revision: int = Field(strict=True, ge=1)


class SharedNamespaceResource(GrantResource):
    kind: Literal["shared_namespace_access"]
    namespace_id: UUID
    root_node_id: UUID
    issuer: str

    @classmethod
    def from_policy(cls, policy: NamespacePolicy) -> Self:
        if policy.kind != "shared":
            raise ValueError("Expected a shared namespace")
        return cls(
            kind="shared_namespace_access", namespace_id=policy.id,
            root_node_id=policy.root_node_id, issuer=policy.issuer,
        )

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {
            "namespace_id": str(self.namespace_id),
            "root_node_id": str(self.root_node_id),
            "issuer": self.issuer,
        }


SharedNamespaceGrant = Grant[SharedNamespaceResource, NamespaceAccess]


class PreparedNamespaceDeletion(NamespaceModel):
    details: NamespaceDetails
    managed_grant_digest: str = Field(default="", pattern=r"^([a-f0-9]{64})?$")
    managed_grant_count: int = Field(default=0, strict=True, ge=0)

    @model_validator(mode="after")
    def require_shared(self) -> Self:
        if self.details.policy.kind != "shared":
            raise ValueError("Only shared namespaces can be deleted")
        return self


type NamespaceDeletionCode = Literal[
    "namespace_not_found", "namespace_revision_conflict", "namespace_root_revision_conflict",
    "namespace_not_empty", "namespace_active_uploads", "namespace_unavailable",
]


class NamespaceDeletionRejection(NamespaceModel):
    code: NamespaceDeletionCode
