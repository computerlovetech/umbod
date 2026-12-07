import asyncio
import sqlite3
import traceback
from collections.abc import AsyncIterator
from pathlib import Path

import aiosqlite
import pytest
import pytest_asyncio
from psycopg import AsyncCursor
from psycopg.errors import ConnectionFailure, InsufficientPrivilege, IoError, QueryCanceled, SyntaxError
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from tests.support.persistence_contracts import row, table
from tests.umbod.infrastructure.persistence.adapters import DATABASE_ADAPTERS, DatabaseAdapter
from umbod.core.persistence import (
    AllFields,
    Database,
    InsertCommand,
    NoFilter,
    PersistenceBusyError,
    PersistenceOperationError,
    Query,
    TransactionMode,
    Unordered,
)
from umbod.infrastructure.persistence.postgresql.database import PostgreSQLDatabase
from umbod.infrastructure.persistence.sqlite.factories import create_unpooled_sqlite_database

_SENSITIVE = "sensitive driver detail"
_DRIVER_ADAPTERS = tuple(adapter for adapter in DATABASE_ADAPTERS if adapter.name != "inmemory")


@pytest_asyncio.fixture(params=_DRIVER_ADAPTERS, ids=[adapter.name for adapter in _DRIVER_ADAPTERS])
async def driver_database(request: pytest.FixtureRequest) -> AsyncIterator[tuple[str, Database]]:
    adapter: DatabaseAdapter = request.param
    async with adapter.open_database(request) as database:
        yield adapter.name, database


def _sqlite_error(code: int) -> sqlite3.OperationalError:
    error = sqlite3.OperationalError(_SENSITIVE)
    setattr(error, "sqlite_errorcode", code)
    return error


def _assert_sanitized(error: BaseException) -> None:
    assert _SENSITIVE not in "".join(traceback.format_exception(error))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sqlite_code", "postgresql_error"),
    ((sqlite3.SQLITE_IOERR_READ, IoError), (sqlite3.SQLITE_PERM, InsufficientPrivilege)),
)
async def test_query_reports_driver_failure_inside_open_session(
    driver_database: tuple[str, Database], monkeypatch: pytest.MonkeyPatch,
    sqlite_code: int, postgresql_error: type[IoError | InsufficientPrivilege],
) -> None:
    backend, database = driver_database
    records, _, _, _ = table("read_driver_error")
    await database.ensure_schema((records,))
    error = _sqlite_error(sqlite_code) if backend == "sqlite" else postgresql_error(_SENSITIVE)

    async def fail_fetch(*_args: object) -> None:
        raise error

    async with database.read_session() as session:
        with monkeypatch.context() as patch:
            patch.setattr(aiosqlite.Cursor if backend == "sqlite" else AsyncCursor, "fetchone", fail_fetch)
            with pytest.raises(PersistenceOperationError, match=r"^Persistence operation failed$") as failure:
                await session.find_one(records, Query(NoFilter(), AllFields(), Unordered()))
    _assert_sanitized(failure.value)


@pytest.mark.asyncio
async def test_mutation_reports_driver_failure_inside_open_session(
    driver_database: tuple[str, Database], monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend, database = driver_database
    records, _, _, _ = table("write_driver_error")
    await database.ensure_schema((records,))
    error = _sqlite_error(sqlite3.SQLITE_IOERR_WRITE) if backend == "sqlite" else IoError(_SENSITIVE)

    async def fail_execute(*_args: object) -> None:
        raise error

    async with database.session(mode=TransactionMode.READ_WRITE) as session:
        with monkeypatch.context() as patch:
            patch.setattr(aiosqlite.Connection if backend == "sqlite" else AsyncCursor, "execute", fail_execute)
            with pytest.raises(PersistenceOperationError, match=r"^Persistence operation failed$") as failure:
                await session.insert(records, InsertCommand(row=row("record")))
    _assert_sanitized(failure.value)


@pytest.mark.asyncio
async def test_sqlite_unopenable_database_maps_checkout_at_port_only(tmp_path: Path) -> None:
    database = create_unpooled_sqlite_database(str(tmp_path / "absent" / "db.sqlite"), create_parent_dirs=False)
    with pytest.raises(PersistenceOperationError, match=r"^Persistence operation failed$"):
        async with database.read_session():
            pytest.fail("an unopenable database must not yield a reader")
    with pytest.raises(sqlite3.OperationalError, match="unable to open"):
        async with database.schema_connection():
            pytest.fail("an unopenable database must not yield a raw schema connection")


@pytest.mark.asyncio
async def test_sqlite_commit_failure_reports_operation_error_and_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = create_unpooled_sqlite_database(str(tmp_path / "commit.sqlite"), create_parent_dirs=False)
    records, _, _, _ = table("commit_failure")
    await database.ensure_schema((records,))

    async def fail_commit(*_args: object) -> None:
        raise _sqlite_error(sqlite3.SQLITE_IOERR_FSYNC)

    with monkeypatch.context() as patch:
        patch.setattr(aiosqlite.Connection, "commit", fail_commit)
        with pytest.raises(PersistenceOperationError) as failure:
            async with database.session(mode=TransactionMode.READ_WRITE) as session:
                await session.insert(records, InsertCommand(row=row("record")))
    _assert_sanitized(failure.value)
    async with database.read_session() as session:
        assert await session.find_many(records, Query(NoFilter(), AllFields(), Unordered())) == ()


@pytest.mark.asyncio
async def test_sqlite_busy_snapshot_reports_busy_inside_transaction(tmp_path: Path) -> None:
    database = create_unpooled_sqlite_database(str(tmp_path / "busy.sqlite"), create_parent_dirs=False)
    records, _, _, _ = table("busy_records")
    await database.ensure_schema((records,))
    async with database.session(mode=TransactionMode.READ_WRITE) as reader:
        await reader.find_many(records, Query(NoFilter(), AllFields(), Unordered()))
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as writer:
            await writer.insert(records, InsertCommand(row=row("first")))
        with pytest.raises(PersistenceBusyError):
            await reader.insert(records, InsertCommand(row=row("second")))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", (TransactionMode.READ_WRITE, TransactionMode.TRY_SERIALIZED_WRITE))
async def test_postgresql_checkout_timeout_reports_busy(
    monkeypatch: pytest.MonkeyPatch, mode: TransactionMode,
) -> None:
    async def fail_checkout(*_args: object, **_kwargs: object) -> None:
        raise PoolTimeout(_SENSITIVE)

    pool = AsyncConnectionPool(open=False)
    monkeypatch.setattr(pool, "getconn", fail_checkout)
    database = PostgreSQLDatabase(pool, schema="public")
    with pytest.raises(PersistenceBusyError) as failure:
        async with database.session(mode=mode):
            pytest.fail("checkout timeout must not yield a writer")
    _assert_sanitized(failure.value)


@pytest.mark.asyncio
async def test_postgresql_checkout_connection_failure_reports_operation_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_checkout(*_args: object, **_kwargs: object) -> None:
        raise ConnectionFailure(_SENSITIVE)

    pool = AsyncConnectionPool(open=False)
    monkeypatch.setattr(pool, "getconn", fail_checkout)
    database = PostgreSQLDatabase(pool, schema="public")
    with pytest.raises(PersistenceOperationError) as failure:
        async with database.read_session():
            pytest.fail("connection failure must not yield a reader")
    _assert_sanitized(failure.value)


@pytest.mark.asyncio
async def test_missing_backing_table_reports_persistence_unavailable(
    driver_database: tuple[str, Database],
) -> None:
    _, database = driver_database
    records, _, _, _ = table("missing_backing_table")
    recovery, _, _, _ = table("driver_recovery")
    await database.ensure_schema((recovery,))
    with pytest.raises(PersistenceOperationError, match=r"^Persistence operation failed$"):
        async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
            await session.find_one(records, Query(NoFilter(), AllFields(), Unordered()))
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await session.insert(recovery, InsertCommand(row=row("recovered")))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sqlite_code", "postgresql_error"),
    ((sqlite3.SQLITE_INTERRUPT, QueryCanceled), (sqlite3.SQLITE_ERROR, SyntaxError)),
)
async def test_driver_query_cancellation_and_sql_misuse_are_not_translated(
    driver_database: tuple[str, Database], monkeypatch: pytest.MonkeyPatch,
    sqlite_code: int, postgresql_error: type[QueryCanceled | SyntaxError],
) -> None:
    backend, database = driver_database
    records, _, _, _ = table("query_not_translated")
    await database.ensure_schema((records,))
    error = _sqlite_error(sqlite_code) if backend == "sqlite" else postgresql_error(_SENSITIVE)

    async def fail_fetch(*_args: object) -> None:
        raise error

    async with database.read_session() as session:
        with monkeypatch.context() as patch:
            patch.setattr(aiosqlite.Cursor if backend == "sqlite" else AsyncCursor, "fetchone", fail_fetch)
            with pytest.raises(type(error)) as failure:
                await session.find_one(records, Query(NoFilter(), AllFields(), Unordered()))
    assert failure.value is error


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", (OSError, RuntimeError, asyncio.CancelledError))
async def test_session_body_errors_are_not_translated(
    driver_database: tuple[str, Database], error_type: type[BaseException],
) -> None:
    _, database = driver_database
    error = error_type("caller failure")
    with pytest.raises(error_type) as failure:
        async with database.read_session():
            raise error
    assert failure.value is error
