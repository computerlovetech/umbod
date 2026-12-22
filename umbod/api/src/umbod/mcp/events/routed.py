from fastmcp.server.dependencies import get_access_token
from pydantic import JsonValue

from umbod.core.callers import CallerSnapshot
from umbod.core.identity_directory.user_models import UserIdentifier
from umbod.core.messaging.event_service import EventService
from umbod.core.messaging.routed_access import verified_event_user
from umbod.core.messaging.routed_events import EventUser, NonblankText
from umbod.core.messaging.routed_provider import RoutedEventProvider, RoutedKind, RoutedSubscription
from umbod.mcp.auth.membership import McpCallerSnapshotMiddleware

from .schemas import ClosedModel, Descriptor, PollParams, occurrence, poll_result


class Inbox(ClosedModel):
    def subscription(self) -> RoutedSubscription:
        return RoutedSubscription(RoutedKind.INBOX)


class Channel(ClosedModel):
    channel_id: NonblankText

    def subscription(self) -> RoutedSubscription:
        return RoutedSubscription(RoutedKind.CHANNEL, self.channel_id)


class Feed(ClosedModel):
    publisher_id: UserIdentifier

    def subscription(self) -> RoutedSubscription:
        return RoutedSubscription(RoutedKind.FEED, self.publisher_id)


class Message(ClosedModel):
    event_type: NonblankText
    payload: dict[str, JsonValue]


_ARGUMENTS = {
    RoutedKind.INBOX: Inbox,
    RoutedKind.CHANNEL: Channel,
    RoutedKind.FEED: Feed,
}
_DESCRIPTIONS = {
    RoutedKind.INBOX: "A message was delivered to your private inbox.",
    RoutedKind.CHANNEL: "A message was delivered to the specified channel.",
    RoutedKind.FEED: "An event was published to the specified user’s shared feed.",
}


class RoutedEvents:
    descriptors = tuple(
        Descriptor(kind.value, _DESCRIPTIONS[kind], _ARGUMENTS[kind], Message)
        for kind in RoutedKind
    )

    def __init__(
        self, snapshots: McpCallerSnapshotMiddleware, service: EventService, provider: RoutedEventProvider,
    ) -> None:
        self._snapshots = snapshots
        self._service = service
        self._provider = provider

    async def eligible_caller(self) -> CallerSnapshot | None:
        token = get_access_token()
        if token is None:
            return None
        snapshot = self._snapshots.current(token)
        if isinstance(snapshot, CallerSnapshot) and isinstance(verified_event_user(snapshot.caller), EventUser):
            return snapshot
        return None

    async def poll(self, caller: CallerSnapshot, params: PollParams) -> dict[str, object]:
        arguments = _ARGUMENTS[RoutedKind(params.name)].model_validate(params.arguments)
        page = await self._service.poll(
            self._provider, caller, arguments.subscription(), cursor=params.cursor,
            max_age_ms=params.max_age_ms, max_events=params.max_events,
        )
        return poll_result(page, [
            occurrence(
                delivery.event_id, params.name, delivery.occurred_at,
                Message(event_type=delivery.event_type, payload=delivery.payload),
            )
            for delivery in page.changes
        ])
