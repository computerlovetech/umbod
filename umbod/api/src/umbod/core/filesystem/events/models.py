from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


class ChangeKind(StrEnum):
    CONTENT_CHANGED = "filesystem.file.content_changed"
    METADATA_CHANGED = "filesystem.file.metadata_changed"
    CHILD_CREATED = "filesystem.directory.child_created"
    CHILD_REMOVED = "filesystem.directory.child_removed"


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
