from datetime import datetime, timedelta
from typing import Self
from uuid import UUID

from pydantic import ConfigDict, model_validator

from umbod.proxies import Model

from ..events.models import Change, ChangeKind


class FileRevision(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    revision: int


class Child(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    child_id: UUID


class ManagedChild(Child):
    namespace_root_id: UUID


class ChangeDocument(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    kind: ChangeKind
    node_id: UUID
    event_id: UUID
    occurred_at: datetime
    details: FileRevision | ManagedChild | Child

    @model_validator(mode="after")
    def validate_change(self) -> Self:
        if self.occurred_at.utcoffset() != timedelta(0):
            raise ValueError("Change timestamp must be UTC")
        file_change = self.kind in (ChangeKind.CONTENT_CHANGED, ChangeKind.METADATA_CHANGED)
        if file_change != isinstance(self.details, FileRevision):
            raise ValueError("Change kind does not match details")
        return self

    @classmethod
    def from_change(cls, change: Change) -> Self:
        details: FileRevision | Child
        match change.revision, change.child_id, change.namespace_root_id:
            case int(revision), None, None:
                details = FileRevision(revision=revision)
            case None, UUID() as child_id, UUID() as root:
                details = ManagedChild(child_id=child_id, namespace_root_id=root)
            case None, UUID() as child_id, None:
                details = Child(child_id=child_id)
            case _:
                raise ValueError("Invalid change details")
        return cls(
            kind=change.kind,
            node_id=change.node_id,
            event_id=change.event_id,
            occurred_at=change.occurred_at,
            details=details,
        )

    def change(self, *, position: int, kind: ChangeKind, node_id: UUID) -> Change:
        if self.kind != kind or self.node_id != node_id:
            raise ValueError("Change does not match journal topic")
        details = self.details
        return Change(
            sequence=position,
            event_id=self.event_id,
            occurred_at=self.occurred_at,
            kind=self.kind,
            node_id=self.node_id,
            revision=details.revision if isinstance(details, FileRevision) else None,
            child_id=details.child_id if isinstance(details, Child) else None,
            namespace_root_id=details.namespace_root_id if isinstance(details, ManagedChild) else None,
        )
