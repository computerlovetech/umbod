from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from tests.persistence_runtime import create_inmemory_runtime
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


DATABASE_ADAPTERS = (
    DatabaseAdapter("inmemory", _open_inmemory_database),
    DatabaseAdapter("sqlite", _open_sqlite_database),
)
