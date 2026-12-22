from uuid import UUID

from umbod.core.callers import CallerSnapshot
from umbod.core.filesystem.authorization import PermissionDenied
from umbod.core.filesystem.events.models import Change, ChangeKind
from umbod.core.filesystem.events.service import FilesystemEventProvider, FilesystemEventRequest
from umbod.core.messaging.event_service import EventAccessDenied, EventService
from umbod.mcp.filesystem import FilesystemToolVisibility
from umbod.mcp.filesystem.nodes import file_resource_uri

from .schemas import ClosedModel, Descriptor, PollParams, occurrence, poll_result


class Subscription(ClosedModel):
    node_id: UUID


class FileChange(Subscription):
    revision: int
    uri: str


class DirectoryChange(Subscription):
    child_id: UUID


_DESCRIPTIONS = {
    ChangeKind.CONTENT_CHANGED: "The watched file’s content was replaced.",
    ChangeKind.METADATA_CHANGED: "The watched file’s metadata, name or parent changed.",
    ChangeKind.CHILD_CREATED: "A file or directory was added directly to the watched directory.",
    ChangeKind.CHILD_REMOVED: "A file or directory was removed directly from the watched directory.",
}


def _file_event(kind: ChangeKind) -> bool:
    return kind in {ChangeKind.CONTENT_CHANGED, ChangeKind.METADATA_CHANGED}


def _render(change: Change) -> dict[str, object]:
    if _file_event(change.kind):
        data = FileChange(node_id=change.node_id, revision=change.revision, uri=file_resource_uri(change.node_id))
    else:
        data = DirectoryChange(node_id=change.node_id, child_id=change.child_id)
    return occurrence(str(change.event_id), change.kind.value, change.occurred_at, data)


class FilesystemEvents:
    descriptors = tuple(
        Descriptor(kind.value, _DESCRIPTIONS[kind], Subscription, FileChange if _file_event(kind) else DirectoryChange)
        for kind in ChangeKind
    )

    def __init__(
        self, visibility: FilesystemToolVisibility, service: EventService, provider: FilesystemEventProvider,
    ) -> None:
        self._visibility = visibility
        self._service = service
        self._provider = provider

    async def eligible_caller(self) -> CallerSnapshot | None:
        return await self._visibility.eligible_caller()

    async def poll(self, caller: CallerSnapshot, params: PollParams) -> dict[str, object]:
        arguments = Subscription.model_validate(params.arguments)
        request = FilesystemEventRequest(kind=ChangeKind(params.name), node_id=arguments.node_id)
        try:
            page = await self._service.poll(
                self._provider, caller, request, cursor=params.cursor,
                max_age_ms=params.max_age_ms, max_events=params.max_events,
            )
        except PermissionDenied:
            raise EventAccessDenied() from None
        return poll_result(page, [_render(change) for change in page.changes])
