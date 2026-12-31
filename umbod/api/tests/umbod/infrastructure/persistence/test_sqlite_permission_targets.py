from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.filesystem.managed_grants import ACCESS, ADMIN, ISSUER, issue_target, shared_namespace
from tests.umbod.core.permissions.connector_grants.persisted_targets import (
    prepare_targets,
    verify_reloaded_grants,
    verify_removal,
)
from umbod.core.filesystem.target_grants import (
    FilesystemGrantManagementService, FilesystemGrantSnapshot, NamespaceAssignment,
)
from umbod.core.filesystem.activation import filesystem_activation
from umbod.core.group_grants.gates import DomainOptInResource
from umbod.core.group_grants.models import Grant, GrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.group_grants.store import DatabaseGrantReader, DatabaseGrantStore
from umbod.core.persistence import Database, TransactionMode


_LEGACY = {"filesystem", "filesystem_node_shares", "skills"}
_Marker = Grant[DomainOptInResource, Literal["enable"]]


async def _markers(database: Database, target: GrantTarget) -> set[str]:
    async with database.read_session() as session:
        reader = DatabaseGrantReader(session, "domain_opt_in", _Marker, registry=DEFAULT_TARGET_REGISTRY)
        return {entry.resource.domain for entry in await reader.list_for_target(target)}


@asynccontextmanager
async def _open_database(path: Path) -> AsyncIterator[Database]:
    runtime = await prepared_sqlite_runtime(path)
    try:
        yield runtime.database
    finally:
        await runtime.shutdown()


async def _legacy_target(database: Database) -> tuple[GrantTarget, tuple[NamespaceAssignment, ...]]:
    registry = DEFAULT_TARGET_REGISTRY
    target = await issue_target(database)
    namespace = await shared_namespace(database, "Shared")
    direct = (NamespaceAssignment(namespace_id=namespace.id, access="read_write"),)
    service = FilesystemGrantManagementService(database, ACCESS, ISSUER, registry=registry)
    initial = await service.read(ADMIN, target)
    await service.replace(
        ADMIN, target, expected_etag=initial.etag, enabled=False, node_shares_enabled=False, direct=direct,
    )
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        store = DatabaseGrantStore(session, "domain_opt_in", _Marker, registry=registry)
        await store.add_many(tuple(
            _Marker(target=target, resource=DomainOptInResource(kind="domain_opt_in", domain=name), action="enable")
            for name in _LEGACY
        ))
    return target, direct


async def _review_grants(
    database: Database, target: GrantTarget, direct: tuple[NamespaceAssignment, ...],
) -> FilesystemGrantSnapshot:
    registry = DEFAULT_TARGET_REGISTRY
    service = FilesystemGrantManagementService(database, ACCESS, ISSUER, registry=registry)
    paused = await service.read(ADMIN, target)
    assert not paused.enabled and not paused.node_shares_enabled
    assert paused.namespaces[0].direct == "read_write" and paused.namespaces[0].effective == "none"
    async with database.read_session() as session:
        assert await filesystem_activation(session, target, registry=registry) == (False, False)
    assert await _markers(database, target) == _LEGACY
    enabled = await service.replace(
        ADMIN, target, expected_etag=paused.etag, enabled=True, node_shares_enabled=False, direct=direct,
    )
    assert enabled.namespaces[0].effective == "read_write"
    assert await _markers(database, target) == {"filesystem_v2", "skills"}
    async with database.read_session() as session:
        assert await filesystem_activation(session, target, registry=registry) == (True, False)
    return await service.replace(
        ADMIN, target, expected_etag=enabled.etag, enabled=True, node_shares_enabled=True, direct=direct,
    )


@pytest.mark.asyncio
async def test_legacy_filesystem_consent_is_retired_only_on_save_and_new_choices_survive_restart(tmp_path: Path) -> None:
    path = tmp_path / "consent.sqlite"
    async with _open_database(path) as database:
        target, direct = await _legacy_target(database)
    async with _open_database(path) as upgraded:
        saved = await _review_grants(upgraded, target, direct)
    async with _open_database(path) as reopened:
        service = FilesystemGrantManagementService(reopened, ACCESS, ISSUER, registry=DEFAULT_TARGET_REGISTRY)
        assert await service.read(ADMIN, target) == saved
        assert await _markers(reopened, target) == {"filesystem_v2", "filesystem_node_shares_v2", "skills"}


@pytest.mark.asyncio
async def test_registered_recipients_reopen_and_remove_only_their_own_assignments(tmp_path: Path) -> None:
    path = tmp_path / "targets.sqlite"
    runtime = await prepared_sqlite_runtime(path)
    try:
        state = await prepare_targets(runtime.database)
    finally:
        await runtime.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        await verify_reloaded_grants(reopened.database, state)
        await verify_removal(reopened.database, state)
    finally:
        await reopened.shutdown()
