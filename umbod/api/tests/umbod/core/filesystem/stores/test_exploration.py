from asyncio import CancelledError
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
import pytest_asyncio

from umbod.core.filesystem import NodeId, PrincipalType
from umbod.core.filesystem.authorization import ResolvedIdentity
from umbod.core.filesystem.errors import StorageFailure
from umbod.core.filesystem.stores.exploration import DatabaseBrowseScopeReader
from umbod.core.filesystem.stores.namespaces import (
    NAMESPACE_TABLE,
    NamespaceKey,
    NamespaceRecord,
    namespace_policies,
    persist_policy,
)
from umbod.core.persistence import (
    Database,
    PersistenceBusyError,
    PersistenceDecodingError,
    PersistenceOperationError,
    PersistenceRuntime,
    ReadSession,
    TransactionMode,
    UpsertCommand,
)
from tests.support.filesystem.authorization import principal
from tests.support.filesystem.namespaces import personal_directory
from tests.umbod.core.filesystem.test_verified_identity import snapshot


@pytest.fixture
def identity() -> ResolvedIdentity:
    return ResolvedIdentity(user=principal("alice", PrincipalType.USER, "issuer"), groups=frozenset())


@pytest_asyncio.fixture
async def discoverable_directory_id(filesystem_runtime: PersistenceRuntime) -> NodeId:
    directory = await personal_directory(filesystem_runtime.database, snapshot("alice", "issuer", ()))
    return directory.id


def _fail_on_read_exit(database: Database, monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    read_session = database.read_session

    @asynccontextmanager
    async def failing_read_session() -> AsyncIterator[ReadSession]:
        async with read_session() as session:
            yield session
        raise error

    monkeypatch.setattr(database, "read_session", failing_read_session)


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [PersistenceOperationError, PersistenceBusyError])
async def test_read_session_exit_failure_takes_precedence_over_discovery_denial(
    filesystem_runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch,
    identity: ResolvedIdentity, error_type: type[RuntimeError],
) -> None:
    database = filesystem_runtime.database
    error = error_type("read session exit failed")
    _fail_on_read_exit(database, monkeypatch, error)

    with pytest.raises(StorageFailure, match=r"^Filesystem exploration read failed$") as failure:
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


@pytest.mark.asyncio
async def test_read_session_exit_failure_prevents_returning_a_discoverable_scope(
    filesystem_runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch,
    identity: ResolvedIdentity, discoverable_directory_id: NodeId,
) -> None:
    database = filesystem_runtime.database
    reader = DatabaseBrowseScopeReader(database)
    await reader.read_scope(discoverable_directory_id, identity)
    _fail_on_read_exit(database, monkeypatch, PersistenceOperationError("read session exit failed"))

    with pytest.raises(StorageFailure, match=r"^Filesystem exploration read failed$"):
        await reader.read_scope(discoverable_directory_id, identity)


@pytest.mark.asyncio
async def test_unexpected_read_session_exit_error_propagates(
    filesystem_runtime: PersistenceRuntime, monkeypatch: pytest.MonkeyPatch, identity: ResolvedIdentity,
) -> None:
    database = filesystem_runtime.database
    error = ValueError("unexpected session defect")
    _fail_on_read_exit(database, monkeypatch, error)

    with pytest.raises(ValueError, match=r"^unexpected session defect$") as failure:
        await DatabaseBrowseScopeReader(database).read_scope(uuid4(), identity)

    assert failure.value is error


@pytest.mark.asyncio
async def test_duplicate_namespace_roots_fail_closed_as_storage_failure(
    filesystem_runtime: PersistenceRuntime, identity: ResolvedIdentity, discoverable_directory_id: NodeId,
) -> None:
    database = filesystem_runtime.database
    async with database.session(mode=TransactionMode.READ_WRITE) as session:
        policies = await namespace_policies(session)
        await persist_policy(session, policies[0].model_copy(update={"id": uuid4()}))

    with pytest.raises(StorageFailure, match=r"^Filesystem exploration read failed$"):
        await DatabaseBrowseScopeReader(database).read_scope(discoverable_directory_id, identity)


@pytest.mark.asyncio
async def test_invalid_stored_namespace_record_fails_closed_as_storage_failure(
    filesystem_runtime: PersistenceRuntime, identity: ResolvedIdentity, discoverable_directory_id: NodeId,
) -> None:
    database = filesystem_runtime.database
    async with database.session(mode=TransactionMode.READ_WRITE) as session:
        policy = (await namespace_policies(session))[0]
        key = NamespaceKey(namespace_id=str(policy.id))
        record = NamespaceRecord.model_construct(namespace_id=key.namespace_id, root_node_id=str(uuid4()), payload=policy)
        await session.upsert(NAMESPACE_TABLE, UpsertCommand(key=key, row=record))

    with pytest.raises(StorageFailure, match=r"^Filesystem exploration read failed$") as failure:
        await DatabaseBrowseScopeReader(database).read_scope(discoverable_directory_id, identity)

    assert isinstance(failure.value.__cause__, PersistenceDecodingError)
