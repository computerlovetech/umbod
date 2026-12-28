from pydantic import JsonValue

from umbod.core.identity_directory.user_models import UserIdentifier
from umbod.proxies import Model

from .event_reader import EventDefinition, EventOccurrence
from .routed_events import NonblankText
from .routed_provider import RoutedDelivery, RoutedKind, RoutedSubscription


class InboxArguments(Model, extra="forbid"):
    pass


class ChannelArguments(Model, extra="forbid"):
    channel_id: NonblankText


class FeedArguments(Model, extra="forbid"):
    publisher_id: UserIdentifier


class Message(Model, extra="forbid"):
    event_type: NonblankText
    payload: dict[str, JsonValue]


class InboxMessage(Message):
    pass


class ChannelMessage(Message):
    pass


class FeedEvent(Message):
    pass


def _definition(
    kind: RoutedKind, description: str, arguments: type[InboxArguments | ChannelArguments | FeedArguments],
    payload: type[Message],
) -> EventDefinition[RoutedSubscription, RoutedDelivery]:
    def criteria(model: Model) -> RoutedSubscription:
        validated = arguments.model_validate(model)
        if isinstance(validated, ChannelArguments):
            return RoutedSubscription(kind, validated.channel_id)
        if isinstance(validated, FeedArguments):
            return RoutedSubscription(kind, validated.publisher_id)
        return RoutedSubscription(kind)

    def project(delivery: RoutedDelivery) -> EventOccurrence:
        data = payload(event_type=delivery.event_type, payload=delivery.payload)
        return EventOccurrence(delivery.event_id, delivery.occurred_at, data)

    return EventDefinition(kind.value, description, arguments, payload, criteria, project)


ROUTED_EVENTS: tuple[EventDefinition[RoutedSubscription, RoutedDelivery], ...] = (
    _definition(RoutedKind.INBOX, "A message was delivered to your private inbox.", InboxArguments, InboxMessage),
    _definition(RoutedKind.CHANNEL, "A message was delivered to the specified channel.", ChannelArguments, ChannelMessage),
    _definition(RoutedKind.FEED, "An event was published to the specified user’s shared feed.", FeedArguments, FeedEvent),
)
