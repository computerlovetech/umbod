from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from umbod.core.callers.models import CallerContext
from umbod.core.groups.models import GroupInstance
from umbod.proxies import Model

NonblankText = Annotated[str, Field(strict=True, pattern=r"\S")]
EventPosition = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]


def is_event_identity_component(value: str) -> bool:
    return bool(value.strip()) and all(
        not "\ud800" <= point <= "\udfff" for point in value
    )


def _require_identity_component(value: str) -> str:
    if not is_event_identity_component(value):
        raise ValueError(
            "Identity component must not be blank or contain Unicode surrogates"
        )
    return value


EventIdentityComponent = Annotated[
    str, Field(strict=True), AfterValidator(_require_identity_component)
]


class EventUser(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    issuer: EventIdentityComponent
    subject: EventIdentityComponent


class UserEventOrigin(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    user: EventUser
    kind: Literal["user"] = "user"


class SystemEventOrigin(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: NonblankText
    kind: Literal["system"] = "system"


EventOrigin = Annotated[
    UserEventOrigin | SystemEventOrigin, Field(discriminator="kind")
]


class RoutedEvent(Model):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    event_type: NonblankText
    occurred_at: AwareDatetime
    origin: EventOrigin
    payload: dict[str, JsonValue]


class PrivateInbox(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    user: EventUser
    kind: Literal["private_inbox"] = "private_inbox"


class ChannelFeed(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    channel_id: NonblankText
    kind: Literal["channel"] = "channel"


class SharedUserFeed(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    publisher: EventUser
    kind: Literal["shared_user_feed"] = "shared_user_feed"


EventDestination = Annotated[
    PrivateInbox | ChannelFeed | SharedUserFeed, Field(discriminator="kind")
]


class PublishRoutedEvent(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    event: RoutedEvent
    destinations: Annotated[frozenset[EventDestination], Field(min_length=1)]

    @model_validator(mode="after")
    def require_shared_feed_owner(self) -> "PublishRoutedEvent":
        for destination in self.destinations:
            if isinstance(
                destination, SharedUserFeed
            ) and self.event.origin != UserEventOrigin(user=destination.publisher):
                raise ValueError(
                    "An event may only be shared to its verified publisher's feed"
                )
        return self


class ChannelGroupGrant(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    channel: ChannelFeed
    group: GroupInstance
    after_position: EventPosition


class SharedFeedGrant(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    feed: SharedUserFeed
    follower: EventUser
    after_position: EventPosition


class RoutedEventReader(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    caller: CallerContext
    authorized_group_instances: frozenset[GroupInstance]
    grant_snapshot_position: EventPosition
    active_channel_grants: frozenset[ChannelGroupGrant]
    active_shared_feed_grants: frozenset[SharedFeedGrant]


class ReadRoutedEvents(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    destination: EventDestination
    after_position: EventPosition
    limit: Annotated[int, Field(strict=True, ge=1, le=100)]


class RoutedEventOccurrence(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    position: Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
    event: RoutedEvent


class RoutedEventPage(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    events: tuple[RoutedEventOccurrence, ...]


class RoutedEventReadDenied(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)


RoutedEventReadResult = RoutedEventPage | RoutedEventReadDenied
