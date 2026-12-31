from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import TypeVar
from unittest.mock import Mock

import pytest
from pydantic import BaseModel

from umbod.core.filesystem.models import NodeId
from umbod.core.filesystem.stores.schema import GRANT_TABLE, GrantRecord
from umbod.core.persistence import Database, DatabaseSession, PersistenceDecodingError, Query, ReadSession, Table, TransactionMode

RowT = TypeVar("RowT", bound=BaseModel)
KeyT = TypeVar("KeyT", bound=BaseModel)
ResultT = TypeVar("ResultT", bound=BaseModel)


def fail_stored_grant_decoding(database: Database, node_id: NodeId, monkeypatch: pytest.MonkeyPatch) -> None:
    original_session = database.session
    original_read = database.read_session

    def corrupt(session: ReadSession) -> Mock:
        async def find_many(table: Table[RowT, KeyT], query: Query[RowT, ResultT]) -> Sequence[ResultT]:
            rows = await session.find_many(table, query)
            if table == GRANT_TABLE and any(
                isinstance(row, GrantRecord) and row.node_id == str(node_id) for row in rows
            ):
                raise PersistenceDecodingError(table.name, "payload", ValueError("Invalid stored grant"))
            return rows

        failing = Mock(spec=session, wraps=session)
        failing.find_many.side_effect = find_many
        return failing

    @asynccontextmanager
    async def failing_session(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with original_session(mode=mode) as session:
            yield corrupt(session)

    @asynccontextmanager
    async def failing_read() -> AsyncIterator[ReadSession]:
        async with original_read() as session:
            yield corrupt(session)

    monkeypatch.setattr(database, "session", failing_session)
    monkeypatch.setattr(database, "read_session", failing_read)
