from typing import TYPE_CHECKING, cast
from uuid import UUID

from umbod.core.persistence import (
    AllFields, DatabaseSession, DeleteQuery, Equals, Field, LessThan, Query, ReadSession, Table, Unordered,
)
from umbod.proxies import PydanticModel

if TYPE_CHECKING:
    from .downstream_setup_schema import ReviewRow
    from .native_setup_schema import SetupRow as NativeRow
    from .portable.setup.schema import SetupRow as PortableRow


type _RetainedSetup = ReviewRow | NativeRow | PortableRow


async def purge_setups[Row: PydanticModel, Key: PydanticModel](
    session: DatabaseSession, table: Table[Row, Key], purge_at: Field[Row, int], now: int,
) -> None:
    due = cast(LessThan[Row, object], LessThan(purge_at, now + 1))
    await session.delete(table, DeleteQuery(due))


async def find_setup[Row: PydanticModel, Key: PydanticModel](
    session: ReadSession, table: Table[Row, Key], column: Field[Row, str], key: UUID,
) -> Row | None:
    matches = cast(Equals[Row, object], Equals(column, str(key)))
    return await session.find_one(table, Query[Row, Row](matches, AllFields(), Unordered()))


async def key_in_use[Row: _RetainedSetup, Key: PydanticModel](
    session: ReadSession, table: Table[Row, Key], column: Field[Row, str], key: UUID, now: int,
) -> bool:
    row = await find_setup(session, table, column, key)
    return row is not None and row.purge_at > now
