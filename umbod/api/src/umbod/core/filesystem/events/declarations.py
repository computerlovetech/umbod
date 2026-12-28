from uuid import UUID

from umbod.core.messaging.event_reader import EventDefinition, EventOccurrence
from umbod.proxies import Model

from .models import Change, ChangeKind
from .service import FilesystemEventRequest

FILE_RESOURCE_TEMPLATE = "umbod://filesystem/files/{node_id}"


def file_resource_uri(node_id: UUID) -> str:
    return FILE_RESOURCE_TEMPLATE.format(node_id=node_id)


class NodeArguments(Model, extra="forbid"):
    node_id: UUID


class FileChange(Model, extra="forbid"):
    node_id: UUID
    revision: int
    uri: str


class ContentChanged(FileChange):
    pass


class MetadataChanged(FileChange):
    pass


class ChildChange(Model, extra="forbid"):
    node_id: UUID
    child_id: UUID


class ChildCreated(ChildChange):
    pass


class ChildRemoved(ChildChange):
    pass


def _definition(
    kind: ChangeKind, description: str, payload: type[FileChange] | type[ChildChange],
) -> EventDefinition[FilesystemEventRequest, Change]:
    def criteria(arguments: Model) -> FilesystemEventRequest:
        return FilesystemEventRequest(kind, NodeArguments.model_validate(arguments).node_id)

    def project(change: Change) -> EventOccurrence:
        if issubclass(payload, FileChange):
            data = payload.model_validate({
                "node_id": change.node_id, "revision": change.revision, "uri": file_resource_uri(change.node_id),
            })
        else:
            data = payload.model_validate({"node_id": change.node_id, "child_id": change.child_id})
        return EventOccurrence(str(change.event_id), change.occurred_at, data)

    return EventDefinition(kind.value, description, NodeArguments, payload, criteria, project)


FILESYSTEM_EVENTS: tuple[EventDefinition[FilesystemEventRequest, Change], ...] = (
    _definition(ChangeKind.CONTENT_CHANGED, "The watched file’s content was replaced.", ContentChanged),
    _definition(ChangeKind.METADATA_CHANGED, "The watched file’s metadata, name or parent changed.", MetadataChanged),
    _definition(ChangeKind.CHILD_CREATED, "A file or directory was added directly to the watched directory.", ChildCreated),
    _definition(ChangeKind.CHILD_REMOVED, "A file or directory was removed directly from the watched directory.", ChildRemoved),
)
