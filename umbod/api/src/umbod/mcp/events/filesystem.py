from fastmcp_events import EventsExtension

from umbod.core.filesystem.events.declarations import FILESYSTEM_EVENTS
from umbod.core.filesystem.events.models import Change
from umbod.core.filesystem.events.service import FilesystemEventRequest
from umbod.core.messaging.event_reader import EventReader
from umbod.mcp.filesystem import FilesystemToolVisibility

from .readers import register_readers
from .subscriber import SubscriberIdentity


class FilesystemEvents:
    def __init__(
        self, visibility: FilesystemToolVisibility, reader: EventReader[FilesystemEventRequest, Change],
    ) -> None:
        self._visibility = visibility
        self._reader = reader

    def register(self, events: EventsExtension, identity: SubscriberIdentity) -> None:
        register_readers(events, identity, FILESYSTEM_EVENTS, self._visibility.event_caller, self._reader)

    async def visible(self) -> bool:
        return await self._visibility.eligible_caller() is not None
