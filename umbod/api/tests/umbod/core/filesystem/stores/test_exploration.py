from asyncio import CancelledError
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from umbod.core.filesystem import PrincipalType
from umbod.core.filesystem.authorization import PermissionDenied, ResolvedIdentity
from umbod.core.filesystem.errors import StorageFailure
from umbod.core.filesystem.stores.exploration import DatabaseBrowseScopeReader
from umbod.core.persistence import Database, PersistenceRuntime, ReadSession
from tests.support.filesystem.authorization import principal


@pytest.fixture
def identity() -> ResolvedIdentity:
    return ResolvedIdentity(user=principal("alice", PrincipalType.USER, "issuer"), groups=frozenset())


def _fail_on_read_exit(database: Database, monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    read_session = database.read_session

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        raise error

    monkeypatch.setattr(database, "read_session", failing_read_session)


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [OSError, PermissionDenied])
async def test_read_session_exit_failure_takes_precedence_over_discovery_denial(
    filesystem_runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch,
    identity: ResolvedIdentity, error_type: type[Exception],
) -> None:
    database = filesystem_runtime.database
    error = error_type("read session exit failed")
    _fail_on_read_exit(database, monkeypatch, error)

    with pytest.raises(StorageFailure, match="^Filesystem exploration read failed$") as failure:
        await DatabaseBrowseScopeReader(database).read_scope(uuid4(), identity)

    assert failure.value.__cause__ is error


@pytest.mark.asyncio
async def test_read_session_exit_cancellation_propagates_instead_of_discovery_denial(
    filesystem_runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch, identity: ResolvedIdentity,
) -> None:
    database = filesystem_runtime.database
    cancellation = CancelledError()
    _fail_on_read_exit(database, monkeypatch, cancellation)

    with pytest.raises(CancelledError) as failure:
        await DatabaseBrowseScopeReader(database).read_scope(uuid4(), identity)

    assert failure.value is cancellation
