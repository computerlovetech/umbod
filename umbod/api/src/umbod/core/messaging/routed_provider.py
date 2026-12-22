import hmac
import json
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from pydantic import JsonValue, TypeAdapter, ValidationError

from umbod.core.callers.models import CallerSnapshot, DeclaredIssuer, SubjectIdentity
from umbod.core.identity_directory.store import SessionObservedUsers
from umbod.core.identity_directory.user_models import UserIdentifier
from umbod.core.identity_directory.users import ObservedUserService
from umbod.core.messaging.event_service import EventAccessDenied, EventRow, EventStream
from umbod.core.messaging.routed_access import NoFeedAccess, verified_event_user
from umbod.core.messaging.routed_events import (
    ChannelFeed,
    EventDestination,
    EventUser,
    PrivateInbox,
    ReadRoutedEvents,
    RoutedEventOccurrence,
    SharedUserFeed,
)
from umbod.core.messaging.stores.routed_events import (
    read_routed_page,
    routed_access_in_session,
    routed_head,
)
from umbod.core.messaging.subscription_grants import resolve_routed_reader
from umbod.core.persistence import ReadSession


_PUBLISHER_ID = TypeAdapter(UserIdentifier)


class RoutedKind(StrEnum):
    INBOX = "messaging.inbox.message_received"
    CHANNEL = "messaging.channel.message_received"
    FEED = "messaging.feed.event_published"


@dataclass(frozen=True)
class RoutedSubscription:
    kind: RoutedKind
    target: str | None = None


@dataclass(frozen=True)
class RoutedDelivery:
    event_id: str
    occurred_at: datetime
    event_type: str
    payload: dict[str, JsonValue]


async def _destination(
    session: ReadSession,
    caller: CallerSnapshot,
    viewer: EventUser,
    request: RoutedSubscription,
) -> EventDestination:
    if not isinstance(request.kind, RoutedKind):
        raise ValueError("Invalid routed event kind")
    match request.kind, request.target:
        case RoutedKind.INBOX, None:
            return PrivateInbox(user=viewer)
        case RoutedKind.CHANNEL, str() as channel_id:
            return ChannelFeed(channel_id=channel_id)
        case RoutedKind.FEED, str() as publisher_id:
            users = ObservedUserService(SessionObservedUsers(session), viewer.issuer)
            target = _PUBLISHER_ID.validate_python(publisher_id)
            try:
                identity = await users.resolve(caller.caller, target)
                if not isinstance(
                    identity, SubjectIdentity
                ) or identity.issuer != DeclaredIssuer(value=viewer.issuer):
                    raise EventAccessDenied()
                publisher = EventUser(issuer=viewer.issuer, subject=identity.subject)
            except ValidationError:
                raise EventAccessDenied() from None
            return SharedUserFeed(publisher=publisher)
        case _:
            raise ValueError("Invalid routed event target")


def _binding(
    viewer: EventUser, request: RoutedSubscription, destination: EventDestination
) -> bytes:
    parts = [
        "umbod/routed/events/v1",
        viewer.issuer,
        viewer.subject,
        request.kind.value,
        request.target,
    ]
    if isinstance(destination, SharedUserFeed):
        parts.extend((destination.publisher.issuer, destination.publisher.subject))
    return json.dumps(parts, separators=(",", ":")).encode()


@dataclass(frozen=True)
class _RoutedStream:
    session: ReadSession
    destination: EventDestination
    watermark: int
    after_position: int
    subscription: bytes
    key: bytes = field(repr=False)

    def binding(self) -> bytes:
        return self.subscription

    def _row(self, occurrence: RoutedEventOccurrence) -> EventRow[RoutedDelivery]:
        message = (
            b"umbod/routed/event-id/v1\0"
            + len(self.subscription).to_bytes(8)
            + self.subscription
            + occurrence.position.to_bytes(8)
        )
        event = occurrence.event
        return EventRow(
            sequence=occurrence.position,
            occurred_at=event.occurred_at,
            value=RoutedDelivery(
                event_id=hmac.digest(self.key, message, "sha256").hex(),
                occurred_at=event.occurred_at,
                event_type=event.event_type,
                payload=event.payload,
            ),
        )

    async def read(
        self, *, after: int, through: int, limit: int
    ) -> tuple[EventRow[RoutedDelivery], ...]:
        request = ReadRoutedEvents(
            destination=self.destination,
            after_position=max(after, self.after_position),
            limit=limit,
        )
        page = await read_routed_page(
            self.session, request, request.after_position, min(through, self.watermark)
        )
        return tuple(self._row(occurrence) for occurrence in page.events)

    async def visible(self, value: RoutedDelivery) -> bool:
        del value
        return True


class RoutedEventProvider:
    def __init__(self, cursor_key: str) -> None:
        self._key = cursor_key.encode()

    async def open(
        self, session: ReadSession, caller: CallerSnapshot, request: RoutedSubscription
    ) -> EventStream[RoutedDelivery]:
        viewer = verified_event_user(caller.caller)
        if isinstance(viewer, NoFeedAccess):
            raise EventAccessDenied()
        destination = await _destination(session, caller, viewer, request)
        head = await routed_head(session)
        reader = await resolve_routed_reader(session, caller, destination, through=head)
        if isinstance(reader, NoFeedAccess):
            raise EventAccessDenied()
        access = await routed_access_in_session(session, reader, destination)
        if isinstance(access, NoFeedAccess):
            raise EventAccessDenied()
        return _RoutedStream(
            session=session,
            destination=destination,
            watermark=head,
            after_position=access.after_position,
            subscription=_binding(viewer, request, destination),
            key=self._key,
        )
