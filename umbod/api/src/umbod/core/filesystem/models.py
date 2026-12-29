from datetime import datetime
from enum import StrEnum
from typing import Annotated, Union
from uuid import UUID

from pydantic import ConfigDict, Field, WithJsonSchema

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
    SYSTEM = "system"


class Permission(StrEnum):
    DISCOVER = "discover"
    READ = "read"
    WRITE = "write"
    DELETE = "delete"
    SHARE = "share"


class Principal(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    type: PrincipalType
    issuer: str
    id: str


SYSTEM_ROOT_OWNER = Principal(
    type=PrincipalType.SYSTEM, issuer="umbod:system", id="filesystem-root"
)


class Ownership(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: NodeId
    owner: Principal


class NoOwnership:
    __slots__ = ()


class AccessGrant(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    node_id: NodeId
    principal: Principal
    permissions: set[Permission]
    recursive: bool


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
