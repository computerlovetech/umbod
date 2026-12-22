import json
from hashlib import sha256

from umbod.core.groups import GroupInstance
from umbod.core.messaging import journal
from umbod.core.messaging.routed_events import ChannelFeed, SharedUserFeed
from umbod.core.messaging.stores.subscription_grants import DirectSubscriptionGrant
from umbod.core.persistence import DatabaseSession, ReadSession


def _stream(*fields: str) -> str:
    frame = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
    return "grant-v1-" + sha256(frame.encode("utf-8")).hexdigest()


def group_stream(feed: ChannelFeed | SharedUserFeed, group: GroupInstance) -> str:
    if isinstance(feed, ChannelFeed):
        return _stream("channel-group", feed.channel_id, group.instance_id)
    return _stream(
        "shared-group", feed.publisher.issuer, feed.publisher.subject, group.instance_id
    )


def direct_stream(grant: DirectSubscriptionGrant) -> str:
    return _stream(
        "shared-direct",
        grant.publisher_issuer,
        grant.publisher_subject,
        grant.recipient_issuer,
        grant.recipient_subject,
    )


async def activate(session: DatabaseSession, stream: str) -> None:
    await journal.append(session, stream=stream, topics=("activation",), document="{}")


async def boundary(session: ReadSession, stream: str) -> int:
    return await journal.current_position(session, stream=stream)
