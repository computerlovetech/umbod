from typing import Literal
from uuid import UUID

from umbod.core.persistence import Database, Equals, Field, Fields, Query, ReadSession, Table, Unordered
from umbod.proxies import PydanticModel

from . import downstream_setup_schema as downstream
from .sdk.setup import schema as sdk

ProposalKind = Literal["downstream_mcp", "sdk"]


async def _contains[Row: PydanticModel, Key: PydanticModel](
    session: ReadSession, table: Table[Row, Key], field: Field[Row, str], identifier: UUID,
) -> bool:
    keys = Fields(table.key_codec.model_type, table.key_codec.fields)
    return await session.find_one(table, Query(Equals(field, str(identifier)), keys, Unordered())) is not None


async def resolve_proposal_kind(database: Database, identifier: UUID) -> ProposalKind | Literal["not_found"]:
    matches: list[ProposalKind] = []
    async with database.read_session() as session:
        if await _contains(session, downstream.SETUPS, downstream.SETUP_ID, identifier):
            matches.append("downstream_mcp")
        if await _contains(session, sdk.SETUPS, sdk.SETUP_ID, identifier):
            matches.append("sdk")
    return matches[0] if len(matches) == 1 else "not_found"
