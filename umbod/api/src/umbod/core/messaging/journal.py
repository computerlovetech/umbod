import json
from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256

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
    Unordered,
    UpsertCommand,
)


@dataclass(frozen=True)
class JournalEntry:
    position: int
    document: str


def _validate_stream(stream: str) -> None:
    if not stream:
        raise ValueError("Stream must not be empty")


def _delivery_key(stream: str, topic: str) -> str:
    _validate_stream(stream)
    if not topic:
        raise ValueError("Topic must not be empty")
    if stream == "routed":
        if ":" in topic or not topic.isascii():
            raise ValueError("Invalid routed topic")
        return topic
    frame = json.dumps([stream, topic], ensure_ascii=True, separators=(",", ":"))
    return ":" + b64encode(frame.encode("ascii")).decode("ascii")


def _digest(key: str) -> str:
    return sha256(key.encode("ascii")).hexdigest()


async def append(
    session: DatabaseSession, *, stream: str, topics: tuple[str, ...], document: str
) -> int:
    if not topics:
        raise ValueError("At least one topic is required")
    keys = sorted({_delivery_key(stream, topic) for topic in topics})
    position = await session.insert_generated_integer_key(
        OCCURRENCE_TABLE,
        GeneratedIntegerKeyInsertCommand(
            OccurrenceRecord(position=0, document=document), OCCURRENCE_POSITION
        ),
    )
    for key in keys:
        if not await session.insert(
            DELIVERY_TABLE,
            InsertCommand(
                row=DeliveryRecord(
                    destination_digest=_digest(key),
                    destination=key,
                    position=position,
                )
            ),
        ):
            raise PersistenceOperationError("Journal delivery already exists")
    await session.upsert(
        HEAD_TABLE,
        UpsertCommand(
            key=RoutedHeadKey(stream=stream),
            row=RoutedHeadRecord(stream=stream, position=position),
        ),
    )
    return position


async def current_position(session: ReadSession, *, stream: str) -> int:
    _validate_stream(stream)
    head = await session.find_one(
        HEAD_TABLE,
        Query(
            filter=Equals(HEAD_STREAM, stream),
            projection=AllFields(),
            ordering=Unordered(),
        ),
    )
    return head.position if head is not None else 0


async def read(
    session: ReadSession,
    *,
    stream: str,
    topic: str,
    after: int,
    through: int,
    limit: int,
) -> tuple[JournalEntry, ...]:
    key = _delivery_key(stream, topic)
    if limit <= 0:
        raise ValueError("Limit must be positive")
    if after >= through:
        return ()
    deliveries = await session.find_many(
        DELIVERY_TABLE,
        Query(
            filter=AllOf(
                (
                    Equals(DELIVERY_DIGEST, _digest(key)),
                    Equals(DELIVERY_DESTINATION, key),
                    GreaterThan(DELIVERY_POSITION, after),
                    AnyOf(
                        (
                            LessThan(DELIVERY_POSITION, through),
                            Equals(DELIVERY_POSITION, through),
                        )
                    ),
                )
            ),
            projection=AllFields(),
            ordering=OrderBy((DELIVERY_POSITION,)),
            limit=limit,
        ),
    )
    if not deliveries:
        return ()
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
            "Journal delivery references a missing occurrence"
        )
    return tuple(
        JournalEntry(position=row.position, document=row.document)
        for row in occurrences
    )
