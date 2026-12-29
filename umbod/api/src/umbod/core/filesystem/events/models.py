from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import ConfigDict

from umbod.proxies import Model

from ..authorization.discovery import FilesystemAuthorizationSnapshot


class ChangeKind(StrEnum):
    CONTENT_CHANGED = "filesystem.file.content_changed"
    METADATA_CHANGED = "filesystem.file.metadata_changed"
    CHILD_CREATED = "filesystem.directory.child_created"
    CHILD_REMOVED = "filesystem.directory.child_removed"


class RemovalEvidence(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    deleted: bool
    before: FilesystemAuthorizationSnapshot


@dataclass(frozen=True)
class NoEvidence:
    pass


@dataclass(frozen=True)
class Change:
    sequence: int
    event_id: UUID
    occurred_at: datetime
    kind: ChangeKind
    node_id: UUID
    revision: int | None
    child_id: UUID | None
    namespace_root_id: UUID | None
    removal: RemovalEvidence | NoEvidence = field(default=NoEvidence(), repr=False)
