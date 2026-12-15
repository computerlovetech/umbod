from typing import Literal
from uuid import UUID

from umbod.core.persistence import Database, Equals, Field, Fields, Query, ReadSession, Table, Unordered
from umbod.proxies import PydanticModel

from . import downstream_setup_schema as downstream, native_setup_schema as native
from .portable.setup import schema as portable

ProposalKind = Literal["native", "downstream_mcp", "portable"]


async def _contains[Row: PydanticModel, Key: PydanticModel](
    session: ReadSession, table: Table[Row, Key], field: Field[Row, str], identifier: UUID,
) -> bool:
    keys = Fields(table.key_codec.model_type, table.key_codec.fields)
    return await session.find_one(table, Query(Equals(field, str(identifier)), keys, Unordered())) is not None


async def resolve_proposal_kind(database: Database, identifier: UUID) -> ProposalKind | Literal["not_found"]:
    matches: list[ProposalKind] = []
    async with database.read_session() as session:
        if await _contains(session, native.SETUPS, native.SETUP_ID, identifier):
            matches.append("native")
        if await _contains(session, downstream.SETUPS, downstream.SETUP_ID, identifier):
            matches.append("downstream_mcp")
        if await _contains(session, portable.SETUPS, portable.SETUP_ID, identifier):
            matches.append("portable")
    return matches[0] if len(matches) == 1 else "not_found"
