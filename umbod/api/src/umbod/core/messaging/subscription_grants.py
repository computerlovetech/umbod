from enum import Enum
from typing import Literal

from pydantic import ConfigDict, JsonValue

from umbod.core.callers.models import CallerSnapshot, SubjectIdentity
from umbod.core.group_grants import GrantAddition, GrantResource, GroupGrant
from umbod.core.group_grants.store import (
    DatabaseGroupGrantReader,
    DatabaseGroupGrantStore,
    GrantResourceTooLong,
)
from umbod.core.groups import GroupInstance
from umbod.core.groups.stores.reads import read_group_instance
from umbod.core.identity_directory.store import SessionObservedUsers
from umbod.core.identity_directory.user_models import UserIdentifier
from umbod.core.identity_directory.users import ObservedUserService
from umbod.core.messaging.routed_access import verified_event_user
from umbod.core.messaging.routed_events import (
    EventUser,
    SharedUserFeed,
    is_event_identity_component,
)
from umbod.core.messaging.stores.subscription_grants import (
    DirectSubscriptionGrant,
    add_direct_grant,
    has_direct_grant,
    revoke_direct_grant,
)
from umbod.core.persistence import Database, DatabaseSession, TransactionMode
from umbod.proxies import Model


class SubscriptionGrant(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    feed: SharedUserFeed
    recipient: UserIdentifier | GroupInstance


class SubscriptionGrantResult(Enum):
    APPLIED = "applied"
    DENIED = "denied"
    RECIPIENT_NOT_FOUND = "recipient_not_found"
    RESOURCE_TOO_LONG = "resource_too_long"


class _SharedFeedResource(GrantResource):
    kind: Literal["shared_user_feed"]
    publisher: EventUser

    def canonical_identity_fields(self) -> dict[str, JsonValue]:
        return {"publisher": self.publisher.model_dump(mode="json")}


_Subscribe = GroupGrant[_SharedFeedResource, Literal["subscribe"]]


def _group_grant(feed: SharedUserFeed, group: GroupInstance) -> _Subscribe:
    return _Subscribe(
        resource=_SharedFeedResource(kind=feed.kind, publisher=feed.publisher),
        group_instance_id=group.instance_id,
        action="subscribe",
    )


class SubscriptionGrantService:
    def __init__(self, database: Database, issuer: str) -> None:
        self._database = database
        self._issuer = issuer

    async def can_subscribe(
        self, snapshot: CallerSnapshot, feed: SharedUserFeed
    ) -> bool:
        viewer = verified_event_user(snapshot.caller)
        if not isinstance(viewer, EventUser):
            return False
        async with self._database.read_session() as session:
            direct = DirectSubscriptionGrant.for_users(feed.publisher, viewer)
            if await has_direct_grant(session, direct):
                return True
            grants = DatabaseGroupGrantReader(session, feed.kind, _Subscribe)
            for group_id in snapshot.groups.group_ids:
                group = await read_group_instance(session, group_id)
                if group and _group_grant(feed, group) in await grants.list_for_group(
                    group.instance_id
                ):
                    return True
            return False

    async def grant(
        self, snapshot: CallerSnapshot, grant: SubscriptionGrant
    ) -> SubscriptionGrantResult:
        return await self._change(snapshot, grant, add=True)

    async def revoke(
        self, snapshot: CallerSnapshot, grant: SubscriptionGrant
    ) -> SubscriptionGrantResult:
        return await self._change(snapshot, grant, add=False)

    async def _change(
        self, snapshot: CallerSnapshot, grant: SubscriptionGrant, *, add: bool
    ) -> SubscriptionGrantResult:
        publisher = grant.feed.publisher
        if (
            verified_event_user(snapshot.caller) != publisher
            or publisher.issuer != self._issuer
        ):
            return SubscriptionGrantResult.DENIED
        async with self._database.session(
            mode=TransactionMode.SERIALIZED_WRITE
        ) as session:
            if isinstance(grant.recipient, GroupInstance):
                return await _change_group(
                    session, grant.feed, grant.recipient, add=add
                )
            users = ObservedUserService(SessionObservedUsers(session), self._issuer)
            identity = await users.resolve(snapshot.caller, grant.recipient)
            if not isinstance(
                identity, SubjectIdentity
            ) or not is_event_identity_component(identity.subject):
                return SubscriptionGrantResult.RECIPIENT_NOT_FOUND
            recipient = EventUser(issuer=self._issuer, subject=identity.subject)
            direct = DirectSubscriptionGrant.for_users(publisher, recipient)
            if not direct.fits_key_limit():
                return SubscriptionGrantResult.RESOURCE_TOO_LONG
            if add:
                await add_direct_grant(session, direct)
            else:
                await revoke_direct_grant(session, direct)
            return SubscriptionGrantResult.APPLIED


async def _change_group(
    session: DatabaseSession, feed: SharedUserFeed, group: GroupInstance, *, add: bool
) -> SubscriptionGrantResult:
    if await read_group_instance(session, group.group_id) != group:
        return SubscriptionGrantResult.RECIPIENT_NOT_FOUND
    grants = DatabaseGroupGrantStore(session, feed.kind, _Subscribe)
    assignment = _group_grant(feed, group)
    try:
        if not add:
            await grants.revoke(assignment)
        elif await grants.add(assignment) is GrantAddition.GROUP_NOT_FOUND:
            return SubscriptionGrantResult.RECIPIENT_NOT_FOUND
    except GrantResourceTooLong:
        return SubscriptionGrantResult.RESOURCE_TOO_LONG
    return SubscriptionGrantResult.APPLIED
