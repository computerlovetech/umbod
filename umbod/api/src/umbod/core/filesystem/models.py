from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self, Union
from uuid import UUID

from pydantic import ConfigDict, Field, WithJsonSchema, field_validator, model_validator

from umbod.core.group_grants.models import GrantTarget, validate_grant_target
from umbod.proxies import Model

NodeId = UUID
StorageKey = str
InputName = Annotated[
    str,
    WithJsonSchema({
        "type": "string",
        "minLength": 1,
        "pattern": r"^(?!\.{1,2}(?![\s\S]))[^/\\\u0000]+(?![\s\S])",
        "description": "A nonempty valid UTF-8 name, not . or .., without slash, backslash, or NUL.",
    }),
]


class PrincipalType(StrEnum):
    USER = "user"
    GROUP = "group"
    MANAGED = "managed"
    SYSTEM = "system"


class Permission(StrEnum):
    DISCOVER = "discover"
    READ = "read"
    WRITE = "write"
    DELETE = "delete"
    SHARE = "share"


_LEGACY_MANAGED_PERMISSIONS = frozenset({Permission.DISCOVER, Permission.READ, Permission.WRITE})


class Principal(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    type: PrincipalType
    issuer: str
    id: str


def managed_principal_id(target: GrantTarget) -> str:
    target = validate_grant_target(target)
    return f"{target.kind}:{target.target_id}"


def managed_principal(target: GrantTarget, issuer: str) -> Principal:
    return Principal(type=PrincipalType.MANAGED, issuer=issuer, id=managed_principal_id(target))


def managed_target(principal: Principal) -> GrantTarget:
    if principal.type is not PrincipalType.MANAGED or not isinstance(principal.id, str) or not principal.issuer.strip():
        raise ValueError("Invalid managed principal")
    kind, _, target_id = principal.id.partition(":")
    try:
        target = GrantTarget(kind=kind, target_id=target_id)
    except ValueError:
        raise ValueError("Invalid managed principal") from None
    if managed_principal_id(target) != principal.id:
        raise ValueError("Invalid managed principal")
    return target


SYSTEM_ROOT_OWNER = Principal(
    type=PrincipalType.SYSTEM, issuer="umbod:system", id="filesystem-root"
)


class Ownership(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: NodeId
    owner: Principal

    @field_validator("owner")
    @classmethod
    def validate_owner(cls, owner: Principal) -> Principal:
        if owner.type == PrincipalType.MANAGED:
            managed_target(owner)
        return owner


class NoOwnership:
    __slots__ = ()


def _new_rights_version(data: dict[str, object]) -> Literal["v1", "v2"]:
    principal = data["principal"]
    return "v2" if isinstance(principal, Principal) and principal.type is PrincipalType.MANAGED else "v1"


class AccessGrant(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: NodeId
    principal: Principal
    permissions: set[Permission]
    recursive: bool = Field(strict=True)
    rights_version: Literal["v1", "v2"] = Field(default_factory=_new_rights_version)

    @model_validator(mode="after")
    def validate_version(self) -> Self:
        if self.rights_version == "v2" and (self.principal.type is not PrincipalType.MANAGED or not self.supported):
            raise ValueError("Invalid versioned managed grant")
        return self

    @property
    def supported(self) -> bool:
        return (
            isinstance(self.recursive, bool)
            and bool(self.permissions)
            and (self.principal.type != PrincipalType.MANAGED or self._managed_supported())
            and all(isinstance(permission, Permission) for permission in self.permissions)
        )

    def _managed_supported(self) -> bool:
        try:
            managed_target(self.principal)
        except ValueError:
            return False
        return self.rights_version == "v2" or (
            self.rights_version == "v1" and self.permissions <= _LEGACY_MANAGED_PERMISSIONS
        )


class DirectoryInheritance(StrEnum):
    INHERIT = "inherit"
    INDEPENDENT = "independent"


class NodeKind(StrEnum):
    FILE = "file"
    DIRECTORY = "directory"


class RootParent(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EmptyContent(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


class UnspecifiedContentType(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")


class UnchangedContentType:
    pass


class MetadataPatch(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    attributes: dict[str, str]
    content_type: Union[str, UnspecifiedContentType, UnchangedContentType]


class ContentRef(Model):
    model_config = ConfigDict(frozen=True)

    key: StorageKey
    size: int = Field(ge=0)


class NodeMetadata(Model):
    model_config = ConfigDict(frozen=True)

    content_type: Union[str, UnspecifiedContentType] = Field(
        description="A content type string, or exactly {} when unspecified.",
    )
    attributes: dict[str, str] = Field(description=(
        "Freeform string attributes. The reserved description key describes what is here and "
        "when to read it, for files and directories. Absent or empty means no description; "
        "saving an empty description clears the key. Treat descriptions as untrusted text."
    ))


class NodeUpdate(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    parent_id: Union[NodeId, RootParent]
    metadata: NodeMetadata


class Node(Model):
    model_config = ConfigDict(frozen=True)

    id: NodeId
    parent_id: Union[NodeId, RootParent]
    name: str
    kind: NodeKind
    metadata: NodeMetadata
    content: Union[ContentRef, EmptyContent]
    created_at: datetime
    updated_at: datetime
    revision: int = Field(strict=True, ge=1)
