import json
from base64 import b64encode
from typing import assert_never

from umbod.core.groups.models import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.messaging import journal
from umbod.core.messaging.routed_access import (
    FeedAccess,
    NoFeedAccess,
    resolve_feed_access,
)
from umbod.core.messaging.routed_events import (
    ChannelFeed,
    EventDestination,
    PrivateInbox,
    PublishRoutedEvent,
    ReadRoutedEvents,
    RoutedEvent,
    RoutedEventOccurrence,
    RoutedEventPage,
    RoutedEventReader,
    RoutedEventReadDenied,
    RoutedEventReadResult,
    SharedUserFeed,
)
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    ReadSession,
    TransactionMode,
)

_STREAM = "routed"


def _destination_key(destination: EventDestination) -> str:
    match destination:
        case PrivateInbox(user=user):
            parts = (destination.kind, user.issuer, user.subject)
        case ChannelFeed(channel_id=channel_id):
            parts = (destination.kind, channel_id)
        case SharedUserFeed(publisher=publisher):
            parts = (destination.kind, publisher.issuer, publisher.subject)
        case _:
            assert_never(destination)
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8", errors="surrogatepass"
    )
    return b64encode(encoded).decode("ascii")


async def _publish_in_session(
    session: DatabaseSession, command: PublishRoutedEvent
) -> RoutedEventOccurrence:
    document = command.event.model_dump_json()
    position = await journal.append(
        session,
        stream=_STREAM,
        topics=tuple(_destination_key(item) for item in command.destinations),
        document=document,
    )
    return RoutedEventOccurrence(
        position=position, event=RoutedEvent.model_validate_json(document)
    )


async def routed_head(session: ReadSession) -> int:
    return await journal.current_position(session, stream=_STREAM)


async def routed_access_in_session(
    session: ReadSession, reader: RoutedEventReader, destination: EventDestination
) -> FeedAccess:
    async def is_current_group(group: GroupInstance) -> bool:
        return await read_group_instance(session, group.group_id) == group

    return await resolve_feed_access(reader, destination, is_current_group)


async def read_routed_page(
    session: ReadSession,
    request: ReadRoutedEvents,
    after_position: int,
    through_position: int,
) -> RoutedEventPage:
    occurrences = await journal.read(
        session,
        stream=_STREAM,
        topic=_destination_key(request.destination),
        after=after_position,
        through=through_position,
        limit=request.limit,
    )
    return RoutedEventPage(
        events=tuple(
            RoutedEventOccurrence(
                position=row.position,
                event=RoutedEvent.model_validate_json(row.document),
            )
            for row in occurrences
        )
    )


class DatabaseRoutedEventStream:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def current_position(self) -> int:
        async with self._database.read_session() as session:
            return await routed_head(session)

    async def publish(self, command: PublishRoutedEvent) -> RoutedEventOccurrence:
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            return await _publish_in_session(session, command)

    async def read(
        self, reader: RoutedEventReader, request: ReadRoutedEvents
    ) -> RoutedEventReadResult:
        async with self._database.read_session() as session:
            access = await routed_access_in_session(
                session, reader, request.destination
            )
            if isinstance(access, NoFeedAccess):
                return RoutedEventReadDenied()
            return await read_routed_page(
                session,
                request,
                max(access.after_position, request.after_position),
                reader.grant_snapshot_position,
            )
