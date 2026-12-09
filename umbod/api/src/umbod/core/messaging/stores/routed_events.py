import json
from base64 import b64encode
from hashlib import sha256
from typing import assert_never

from umbod.core.groups.models import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.messaging.routed_access import NoFeedAccess, resolve_feed_access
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
from umbod.core.messaging.stores.routed_schema import (
    DELIVERY_DESTINATION,
    DELIVERY_DIGEST,
    DELIVERY_POSITION,
    DELIVERY_TABLE,
    HEAD_STREAM,
    HEAD_TABLE,
    OCCURRENCE_POSITION,
    OCCURRENCE_TABLE,
    DeliveryRecord,
    OccurrenceRecord,
    RoutedHeadKey,
    RoutedHeadRecord,
)
from umbod.core.persistence import (
    AllFields,
    AllOf,
    AnyOf,
    Database,
    DatabaseSession,
    Equals,
    GeneratedIntegerKeyInsertCommand,
    GreaterThan,
    InsertCommand,
    LessThan,
    OneOf,
    OrderBy,
    PersistenceOperationError,
    Query,
    ReadSession,
    TransactionMode,
    Unordered,
    UpsertCommand,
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


def _destination_digest(key: str) -> str:
    return sha256(key.encode("ascii")).hexdigest()


async def _publish_in_session(
    session: DatabaseSession, command: PublishRoutedEvent
) -> RoutedEventOccurrence:
    document = command.event.model_dump_json()
    position = await session.insert_generated_integer_key(
        OCCURRENCE_TABLE,
        GeneratedIntegerKeyInsertCommand(
            OccurrenceRecord(position=0, document=document), OCCURRENCE_POSITION
        ),
    )
    for key in sorted(
        {_destination_key(destination) for destination in command.destinations}
    ):
        if not await session.insert(
            DELIVERY_TABLE,
            InsertCommand(
                row=DeliveryRecord(
                    destination_digest=_destination_digest(key),
                    destination=key,
                    position=position,
                )
            ),
        ):
            raise PersistenceOperationError("Routed event delivery already exists")
    await session.upsert(
        HEAD_TABLE,
        UpsertCommand(
            key=RoutedHeadKey(stream=_STREAM),
            row=RoutedHeadRecord(stream=_STREAM, position=position),
        ),
    )
    return RoutedEventOccurrence(
        position=position, event=RoutedEvent.model_validate_json(document)
    )


async def _read_events(
    session: ReadSession,
    request: ReadRoutedEvents,
    after_position: int,
    through_position: int,
) -> RoutedEventPage:
    key = _destination_key(request.destination)
    deliveries = await session.find_many(
        DELIVERY_TABLE,
        Query(
            filter=AllOf(
                (
                    Equals(DELIVERY_DIGEST, _destination_digest(key)),
                    Equals(DELIVERY_DESTINATION, key),
                    GreaterThan(DELIVERY_POSITION, after_position),
                    AnyOf(
                        (
                            LessThan(DELIVERY_POSITION, through_position),
                            Equals(DELIVERY_POSITION, through_position),
                        )
                    ),
                )
            ),
            projection=AllFields(),
            ordering=OrderBy((DELIVERY_POSITION,)),
            limit=request.limit,
        ),
    )
    if not deliveries:
        return RoutedEventPage(events=())
    occurrences = await session.find_many(
        OCCURRENCE_TABLE,
        Query(
            filter=OneOf(
                OCCURRENCE_POSITION, tuple(delivery.position for delivery in deliveries)
            ),
            projection=AllFields(),
            ordering=OrderBy((OCCURRENCE_POSITION,)),
        ),
    )
    if len(occurrences) != len(deliveries):
        raise PersistenceOperationError(
            "Routed event delivery references a missing occurrence"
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
            head = await session.find_one(
                HEAD_TABLE,
                Query(
                    filter=Equals(HEAD_STREAM, _STREAM),
                    projection=AllFields(),
                    ordering=Unordered(),
                ),
            )
        return head.position if head is not None else 0

    async def publish(self, command: PublishRoutedEvent) -> RoutedEventOccurrence:
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            return await _publish_in_session(session, command)

    async def read(
        self, reader: RoutedEventReader, request: ReadRoutedEvents
    ) -> RoutedEventReadResult:
        async with self._database.read_session() as session:

            async def is_current_group(group: GroupInstance) -> bool:
                return await read_group_instance(session, group.group_id) == group

            access = await resolve_feed_access(
                reader, request.destination, is_current_group
            )
            if isinstance(access, NoFeedAccess):
                return RoutedEventReadDenied()
            return await _read_events(
                session,
                request,
                max(access.after_position, request.after_position),
                reader.grant_snapshot_position,
            )
