from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from tests.persistence_runtime import create_inmemory_runtime
from tests.umbod.infrastructure.persistence.postgresql.support import postgresql_namespace
from umbod.core.persistence import Database
from umbod.infrastructure.persistence.sqlite.factories import create_unpooled_sqlite_database


DatabaseLifecycle = Callable[[pytest.FixtureRequest], AbstractAsyncContextManager[Database]]


@dataclass(frozen=True)
class DatabaseAdapter:
    name: str
    open_database: DatabaseLifecycle


@asynccontextmanager
async def _open_inmemory_database(_request: pytest.FixtureRequest) -> AsyncIterator[Database]:
    runtime = create_inmemory_runtime()
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


@asynccontextmanager
async def _open_sqlite_database(request: pytest.FixtureRequest) -> AsyncIterator[Database]:
    directory = cast(Path, request.getfixturevalue("tmp_path"))
    yield create_unpooled_sqlite_database(str(directory / "contract.sqlite"), create_parent_dirs=True)


@asynccontextmanager
async def _open_postgresql_database(_request: pytest.FixtureRequest) -> AsyncIterator[Database]:
    async with postgresql_namespace() as namespace, namespace.open_database() as database:
        yield database


DATABASE_ADAPTERS = (
    DatabaseAdapter("inmemory", _open_inmemory_database),
    DatabaseAdapter("sqlite", _open_sqlite_database),
    DatabaseAdapter("postgres", _open_postgresql_database),
)
