from fastmcp.server.dependencies import get_access_token
from fastmcp_events import EventsExtension

from umbod.core.callers import CallerSnapshot
from umbod.core.messaging.event_reader import EventReader
from umbod.core.messaging.routed_access import verified_event_user
from umbod.core.messaging.routed_declarations import ROUTED_EVENTS
from umbod.core.messaging.routed_events import EventUser
from umbod.core.messaging.routed_provider import RoutedDelivery, RoutedSubscription
from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware

from .readers import register_readers
from .subscriber import SubscriberIdentity


class RoutedEvents:
    def __init__(
        self, snapshots: McpCallerSnapshotMiddleware, reader: EventReader[RoutedSubscription, RoutedDelivery],
    ) -> None:
        self._snapshots = snapshots
        self._reader = reader

    def register(self, events: EventsExtension, identity: SubscriberIdentity) -> None:
        register_readers(events, identity, ROUTED_EVENTS, self.eligible_caller, self._reader)

    async def eligible_caller(self) -> CallerSnapshot | None:
        token = get_access_token()
        if token is None:
            return None
        snapshot = self._snapshots.current(token)
        if isinstance(snapshot, CallerSnapshot) and isinstance(verified_event_user(snapshot.caller), EventUser):
            return snapshot
        return None
