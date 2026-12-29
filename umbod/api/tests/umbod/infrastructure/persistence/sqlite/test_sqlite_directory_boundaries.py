import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from umbod.core.filesystem.errors import PolicyDecodingFailure, StorageFailure
from umbod.core.filesystem.models import AccessGrant, DirectoryInheritance, Permission, Principal, PrincipalType
from umbod.core.filesystem.stores.authorization_facts import read_scoped_acls
from umbod.core.messaging import DatabaseEventStream
from umbod.core.persistence import PersistenceDecodingError
from umbod.infrastructure import create_access_control_driver
from umbod.infrastructure.persistence.migrations import IncompatibleMigrationHistory, apply_migrations
from umbod.infrastructure.persistence.sqlite.factories import create_unpooled_sqlite_database
from umbod.infrastructure.persistence.sqlite.migrations import SQLiteMigrationHistory
from umbod.infrastructure.persistence.sqlite.schema_preparation import SQLiteCurrentSchemaPreparation, sqlite_migrations


@pytest.mark.asyncio
async def test_upgrade_preserves_grants_and_empty_boundary_blocks_downgrade(tmp_path: Path) -> None:
    path = str(tmp_path / "upgrade.sqlite")
    database = create_unpooled_sqlite_database(path, create_parent_dirs=True)
    async with database.schema_connection() as connection:
        await apply_migrations(SQLiteMigrationHistory(connection), sqlite_migrations(connection)[:11])
    policies = create_access_control_driver(database=database)
    node_id = uuid4()
    grant = AccessGrant(
        node_id=node_id,
        principal=Principal(type=PrincipalType.USER, issuer="issuer", id="bob"),
        permissions={Permission.DISCOVER, Permission.READ},
        recursive=True,
    )
    await policies.add_grant(grant)
    await SQLiteCurrentSchemaPreparation(database).execute()
    assert await policies.get_inheritance(node_id) is DirectoryInheritance.INHERIT
    await policies.set_inheritance(node_id, DirectoryInheritance.INDEPENDENT)
    assert list(await policies.list_grants(node_id)) == [grant]
    await policies.remove_grant(node_id, grant.principal)

    reopened = create_unpooled_sqlite_database(path, create_parent_dirs=True)
    with pytest.raises(IncompatibleMigrationHistory, match="newer"):
        async with reopened.schema_connection() as connection:
            await apply_migrations(SQLiteMigrationHistory(connection), sqlite_migrations(connection)[:11])
    await SQLiteCurrentSchemaPreparation(reopened).execute()
    policies = create_access_control_driver(database=reopened)
    assert await policies.get_inheritance(node_id) is DirectoryInheritance.INDEPENDENT
    async with reopened.read_session() as session:
        assert await read_scoped_acls(session, (node_id, uuid4()), marker_only=()) == ((), (), frozenset({node_id}))


@pytest.mark.asyncio
async def test_inheritance_invalidation_only_commits_with_changed_mode(tmp_path: Path) -> None:
    path = tmp_path / "mode.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    await SQLiteCurrentSchemaPreparation(database).execute()
    policies = create_access_control_driver(database=database)
    events = DatabaseEventStream(database)
    node_id = uuid4()
    await policies.set_inheritance(node_id, DirectoryInheritance.INDEPENDENT)
    await policies.set_inheritance(node_id, DirectoryInheritance.INDEPENDENT)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TRIGGER fail_event BEFORE INSERT ON messaging_events "
            "BEGIN SELECT RAISE(ABORT, 'event unavailable'); END"
        )
    with pytest.raises(StorageFailure, match="Filesystem persistence failed"):
        await policies.set_inheritance(node_id, DirectoryInheritance.INHERIT)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DROP TRIGGER fail_event")
    assert await policies.get_inheritance(node_id) is DirectoryInheritance.INDEPENDENT
    assert [item.event.event_type for item in await events.list_after(0, 10)] == ["filesystem.discovery_changed"]
    await policies.set_inheritance(node_id, DirectoryInheritance.INHERIT)
    assert await policies.get_inheritance(node_id) is DirectoryInheritance.INHERIT
    assert len(await events.list_after(0, 10)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("corrupt", ["inherit", "unknown"])
async def test_invalid_marker_never_decodes_as_legacy_absence(tmp_path: Path, corrupt: str) -> None:
    path = tmp_path / "corrupt.sqlite"
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    await SQLiteCurrentSchemaPreparation(database).execute()
    policies = create_access_control_driver(database=database)
    node_id = uuid4()
    await policies.set_inheritance(node_id, DirectoryInheritance.INDEPENDENT)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE filesystem_directory_boundaries SET inheritance = ?", (corrupt,))
    with pytest.raises(PolicyDecodingFailure):
        await policies.get_inheritance(node_id)
    async with database.read_session() as session:
        with pytest.raises(PersistenceDecodingError):
            await read_scoped_acls(session, (node_id,), marker_only=())
