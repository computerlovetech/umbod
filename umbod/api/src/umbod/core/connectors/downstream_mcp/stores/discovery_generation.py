from itertools import batched
from typing import cast

from pydantic import ConfigDict

from umbod.proxies import Model
from umbod.core.persistence import AllFields, DatabaseSession, Equals, Field, IntegerCodec, KeyCodec, OneOf, Query, ReadSession, RowCodec, Table, TableIdentity, TextCodec, Unordered, UpsertCommand


class DiscoveryGenerationRecord(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector_id: str
    revision: int


class DiscoveryGenerationKey(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    connector_id: str


_IDENTITY = TableIdentity("downstream_mcp_discovery_generations")
_CONNECTOR_ID = Field[DiscoveryGenerationRecord, str](_IDENTITY, "connector_id", TextCodec())
_REVISION = Field[DiscoveryGenerationRecord, int](_IDENTITY, "revision", IntegerCodec())
DISCOVERY_GENERATION_TABLE = Table(
    _IDENTITY,
    RowCodec(DiscoveryGenerationRecord, cast(tuple[Field[DiscoveryGenerationRecord, object], ...], (_CONNECTOR_ID, _REVISION))),
    KeyCodec(DiscoveryGenerationKey, cast(tuple[Field[DiscoveryGenerationRecord, object], ...], (_CONNECTOR_ID,))),
)


async def discovery_generations(session: ReadSession, connector_ids: frozenset[str]) -> dict[str, int]:
    revisions: dict[str, int] = {}
    for batch in batched(connector_ids, 200):
        rows = await session.find_many(
            DISCOVERY_GENERATION_TABLE, Query(OneOf(_CONNECTOR_ID, batch), AllFields(), Unordered()),
        )
        revisions.update((row.connector_id, row.revision) for row in rows)
    return revisions


async def discovery_generation(session: DatabaseSession, connector_id: str) -> int:
    row = await session.find_one(DISCOVERY_GENERATION_TABLE, Query(
        filter=Equals(_CONNECTOR_ID, connector_id), projection=AllFields(), ordering=Unordered(),
    ))
    return 0 if row is None else row.revision


async def advance_discovery_generation(session: DatabaseSession, connector_id: str) -> None:
    revision = await discovery_generation(session, connector_id)
    await session.upsert(DISCOVERY_GENERATION_TABLE, UpsertCommand(
        key=DiscoveryGenerationKey(connector_id=connector_id),
        row=DiscoveryGenerationRecord(connector_id=connector_id, revision=revision + 1),
    ))
