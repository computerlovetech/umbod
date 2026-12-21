from typing import Protocol, cast

from pydantic import ConfigDict

from umbod.proxies import Model
from umbod.core.persistence import (
    Database,
    DatabaseSession,
    Field,
    InsertCommand,
    IntegerCodec,
    KeyCodec,
    RowCodec,
    Table,
    TableIdentity,
    TextCodec,
    TransactionMode,
)


class ApprovalNonceConsumption(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    nonce: str
    expires_at: int


class ApprovalNonceConsumptionKey(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    nonce: str


class ApprovalNonceStore(Protocol):
    async def consume(self, consumption: ApprovalNonceConsumption) -> bool: ...


_IDENTITY = TableIdentity("connector_approval_nonces")
_NONCE = Field[ApprovalNonceConsumption, str](_IDENTITY, "nonce", TextCodec())
_EXPIRES_AT = Field[ApprovalNonceConsumption, int](_IDENTITY, "expires_at", IntegerCodec())
APPROVAL_NONCE_TABLE = Table(
    _IDENTITY,
    RowCodec(
        ApprovalNonceConsumption,
        cast(tuple[Field[ApprovalNonceConsumption, object], ...], (_NONCE, _EXPIRES_AT)),
    ),
    KeyCodec(
        ApprovalNonceConsumptionKey,
        cast(tuple[Field[ApprovalNonceConsumption, object], ...], (_NONCE,)),
    ),
)


class DatabaseApprovalNonceStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def consume(self, consumption: ApprovalNonceConsumption) -> bool:
        async with self._database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            return await self.consume_in_session(session, consumption)

    @staticmethod
    async def consume_in_session(session: DatabaseSession, consumption: ApprovalNonceConsumption) -> bool:
        return await session.insert(APPROVAL_NONCE_TABLE, InsertCommand(row=consumption))


__all__ = [
    "APPROVAL_NONCE_TABLE",
    "ApprovalNonceConsumption",
    "ApprovalNonceStore",
    "DatabaseApprovalNonceStore",
]
