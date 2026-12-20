from typing import cast

from pydantic import ConfigDict

from umbod.core.messaging.routed_events import EventIdentityComponent, EventUser
from umbod.core.persistence import (
    AllFields,
    AllOf,
    DatabaseSession,
    DeleteQuery,
    Equals,
    Field,
    KeyCodec,
    Query,
    ReadSession,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
    Unordered,
    UpsertCommand,
)
from umbod.proxies import Model


class DirectSubscriptionGrant(Model):
    model_config = ConfigDict(frozen=True, extra="forbid")

    publisher_issuer: EventIdentityComponent
    publisher_subject: EventIdentityComponent
    recipient_issuer: EventIdentityComponent
    recipient_subject: EventIdentityComponent

    def fits_key_limit(self) -> bool:
        return sum(len(value.encode("utf-8")) for value in (
            self.publisher_issuer, self.publisher_subject,
            self.recipient_issuer, self.recipient_subject,
        )) <= 2048

    @classmethod
    def for_users(
        cls, publisher: EventUser, recipient: EventUser
    ) -> "DirectSubscriptionGrant":
        return cls(
            publisher_issuer=publisher.issuer,
            publisher_subject=publisher.subject,
            recipient_issuer=recipient.issuer,
            recipient_subject=recipient.subject,
        )


_IDENTITY = TableIdentity("messaging_subscription_grants")
_COLUMNS = tuple(
    Field[DirectSubscriptionGrant, str](_IDENTITY, name, TextCodec())
    for name in DirectSubscriptionGrant.model_fields
)
_KEY = cast(tuple[Field[DirectSubscriptionGrant, object], ...], _COLUMNS)
SUBSCRIPTION_GRANT_TABLE = Table(
    _IDENTITY,
    RowCodec(DirectSubscriptionGrant, _KEY),
    KeyCodec(DirectSubscriptionGrant, _KEY),
)


def _exact(grant: DirectSubscriptionGrant) -> AllOf[DirectSubscriptionGrant]:
    return AllOf(tuple(Equals(column, getattr(grant, column.name)) for column in _KEY))


async def has_direct_grant(
    session: ReadSession, grant: DirectSubscriptionGrant
) -> bool:
    row = await session.find_one(
        SUBSCRIPTION_GRANT_TABLE, Query(_exact(grant), AllFields(), Unordered())
    )
    return row is not None


async def add_direct_grant(
    session: DatabaseSession, grant: DirectSubscriptionGrant
) -> None:
    await session.upsert(SUBSCRIPTION_GRANT_TABLE, UpsertCommand(key=grant, row=grant))


async def revoke_direct_grant(
    session: DatabaseSession, grant: DirectSubscriptionGrant
) -> None:
    await session.delete(SUBSCRIPTION_GRANT_TABLE, DeleteQuery(_exact(grant)))
