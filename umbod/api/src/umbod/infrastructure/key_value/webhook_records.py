from time import time_ns

from umbod.core.persistence import (
    AllFields,
    AllOf,
    Database,
    DatabaseSession,
    DeleteQuery,
    Equals,
    Field,
    Fields,
    GreaterThan,
    IntegerCodec,
    KeyCodec,
    LessThan,
    OneOf,
    OrderBy,
    Query,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
    TransactionMode,
    Unordered,
    UpsertCommand,
)
from umbod.proxies import Model


class WebhookKey(Model):
    address: str


class WebhookRecord(WebhookKey):
    expires_us: int
    ciphertext: str


_IDENTITY = TableIdentity("messaging_webhooks")
_ADDRESS = Field[WebhookRecord, str](_IDENTITY, "address", TextCodec())
_EXPIRY = Field[WebhookRecord, int](_IDENTITY, "expires_us", IntegerCodec())
_PAYLOAD = Field[WebhookRecord, str](_IDENTITY, "ciphertext", TextCodec())
WEBHOOK_TABLE = Table(
    _IDENTITY,
    RowCodec(WebhookRecord, (_ADDRESS, _EXPIRY, _PAYLOAD)),
    KeyCodec(WebhookKey, (_ADDRESS,)),
)


def _now_us() -> int:
    return time_ns() // 1000


async def _purge_expired(session: DatabaseSession) -> None:
    expired = LessThan(_EXPIRY, _now_us() + 1)
    keys = await session.find_many(
        WEBHOOK_TABLE,
        Query(expired, Fields(WebhookKey, (_ADDRESS,)), OrderBy((_EXPIRY,)), limit=32),
    )
    if keys:
        addresses = OneOf(_ADDRESS, tuple(key.address for key in keys))
        await session.delete(WEBHOOK_TABLE, DeleteQuery(AllOf((expired, addresses))))


class WebhookRecords:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def find(self, address: str) -> WebhookRecord | None:
        active = AllOf((Equals(_ADDRESS, address), GreaterThan(_EXPIRY, _now_us())))
        async with self._database.read_session() as session:
            return await session.find_one(WEBHOOK_TABLE, Query(active, AllFields(), Unordered()))

    async def replace(self, record: WebhookRecord) -> None:
        async with self._database.session(mode=TransactionMode.READ_WRITE) as session:
            key = WebhookKey(address=record.address)
            await session.upsert(WEBHOOK_TABLE, UpsertCommand(key=key, row=record))
            await _purge_expired(session)

    async def delete(self, address: str) -> bool:
        active = AllOf((Equals(_ADDRESS, address), GreaterThan(_EXPIRY, _now_us())))
        async with self._database.session(mode=TransactionMode.READ_WRITE) as session:
            return await session.delete(WEBHOOK_TABLE, DeleteQuery(active)) > 0
