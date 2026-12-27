import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Optional
from uuid import uuid4

import aiosqlite
import pytest
from messaging.models import MessagingEvent

from tests.umbod.infrastructure.persistence.legacy_sqlite import restore_predecessor_tables
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey, SetCapabilityDescriptionOverride
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, SdkConnectorDrafts
from umbod.core.connectors.sdk.drafts.schema import SDK_CONNECTOR_DRAFT_TABLES
from umbod.core.connectors.sdk.managed.capability_descriptions import DatabaseManagedCapabilityDescriptionReader
from umbod.core.connectors.sdk.managed.pinned_source import (
    DatabasePinnedSdkSourceReader, PinnedSdkSourceUnavailable, read_managed_connector, read_pinned_revision,
)
from umbod.core.connectors.sdk.managed.ports import ManagedCatalogUnavailable
from umbod.core.connectors.sdk.managed.schema import (
    MANAGED_CAPABILITY_DESCRIPTION_TABLE, MANAGED_CONNECTOR_TABLE, ManagedCapabilityDescriptionRow, ManagedConnectorRow,
)
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.messaging import DatabaseEventStream
from umbod.core.persistence import InsertCommand, TransactionMode
from umbod.infrastructure.persistence.sqlite.database import SQLiteDatabase
from umbod.infrastructure.persistence.sqlite.factories import create_unpooled_sqlite_database
from umbod.infrastructure.persistence.sqlite.schema_preparation import SQLiteCurrentSchemaPreparation


async def _shared_draft(database: SQLiteDatabase) -> DraftReceipt:
    author = AdministratorDraftAuthor(DraftAuthor("test-issuer", "author"))
    return await SdkConnectorDrafts(DatabaseDraftStore(database)).create(author, "legacy source")


async def _prepared_database(path: Path) -> SQLiteDatabase:
    database = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    await SQLiteCurrentSchemaPreparation(database).execute()
    return database


@pytest.mark.asyncio
async def test_empty_sqlite_database_gets_current_schema_and_indexes(tmp_path: Path) -> None:
    path = tmp_path / "schema.sqlite3"
    database = await _prepared_database(path)
    await DatabaseEventStream(database).append(
        MessagingEvent(event_type="connector.configuration.changed", subject="stored")
    )
    async with aiosqlite.connect(path) as connection:
        table_cursor = await connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
        table_names = {str(row[0]) for row in await table_cursor.fetchall()}
        await table_cursor.close()
        event_index_cursor = await connection.execute("PRAGMA index_list('messaging_events')")
        event_indexes = {str(row[1]) for row in await event_index_cursor.fetchall()}
        await event_index_cursor.close()
        definition_index_cursor = await connection.execute(
            "PRAGMA index_list('downstream_mcp_connector_definitions')"
        )
        definition_indexes = {str(row[1]) for row in await definition_index_cursor.fetchall()}
        await definition_index_cursor.close()
    assert not any(name.startswith("openapi_") for name in table_names)
    assert "personal_access_tokens" in table_names
    assert "messaging_events_type_sequence_idx" in event_indexes
    assert "downstream_mcp_connector_definitions_public_path_uq" in definition_indexes


@pytest.mark.asyncio
async def test_fresh_messaging_checkpoints_reject_negative_sequences(tmp_path: Path) -> None:
    path = tmp_path / "checkpoints.sqlite3"
    await _prepared_database(path)

    with closing(sqlite3.connect(path)) as connection, connection:
        statement = "INSERT INTO messaging_checkpoints (consumer_id, sequence) VALUES (?, ?)"
        connection.execute(statement, ("valid", 0))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute(statement, ("invalid", -1))


@pytest.mark.asyncio
async def test_current_schema_preparation_is_safe_during_concurrent_startup(tmp_path: Path) -> None:
    path = tmp_path / "concurrent.sqlite3"
    first = SQLiteCurrentSchemaPreparation(create_unpooled_sqlite_database(str(path), create_parent_dirs=True))
    second = SQLiteCurrentSchemaPreparation(create_unpooled_sqlite_database(str(path), create_parent_dirs=True))
    await asyncio.gather(first.execute(), second.execute())


@pytest.mark.asyncio
async def test_description_override_schema_initializes_idempotently(tmp_path: Path) -> None:
    path = tmp_path / "descriptions.sqlite"
    database = await _prepared_database(path)
    await SQLiteCurrentSchemaPreparation(database).execute()
    with closing(sqlite3.connect(path)) as connection:
        sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'connector_capability_description_overrides'"
        ).fetchone()[0]
        assert "CHECK" in sql
        assert connection.execute('SELECT count(*) FROM connector_capability_description_overrides').fetchone()[0] == 0


@pytest.mark.asyncio
async def test_legacy_description_override_upgrade_preserves_values_and_revisions(tmp_path: Path) -> None:
    path = tmp_path / "legacy-descriptions.sqlite"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            """CREATE TABLE connector_capability_description_overrides (
                connector_id TEXT PRIMARY KEY NOT NULL,
                connector_kind TEXT NOT NULL CHECK (connector_kind IN ('native', 'downstream_mcp', 'openapi')),
                state TEXT NOT NULL CHECK (state IN ('system', 'overridden')),
                description TEXT,
                revision INTEGER NOT NULL CHECK (revision > 0),
                CHECK ((state = 'system' AND description IS NULL) OR (state = 'overridden' AND description IS NOT NULL AND length(trim(description)) BETWEEN 1 AND 300))
            )"""
        )
        connection.executemany(
            "INSERT INTO connector_capability_description_overrides VALUES (?, ?, ?, ?, ?)",
            (("legacy-system", "native", "system", None, 4),
             ("legacy-override", "downstream_mcp", "overridden", "Kept description", 8)),
        )

    database = await _prepared_database(path)
    store = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    receipt = await _shared_draft(database)
    connector_id = uuid4()
    async with database.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=ManagedConnectorRow(
            draft_id=str(receipt.draft_id), connector_id=str(connector_id), revision_id=str(receipt.revision_id),
            source_sha256=receipt.source_sha256, profile_id="offline", status="inactive",
            declared_connector_id="probe", display_name="SDK probe",
            description="SDK connector used to verify override migration",
            configuration_schema_json='{"type":"object","properties":{},"additionalProperties":false}',
        )))
    command = SetCapabilityDescriptionOverride(
        key=ConnectorCapabilityDescriptionKey(
            kind="sdk", connector_id=sdk_permission_id(connector_id),
        ),
        description="New SDK override",
        expected_revision=0,
    )
    assert (await store.set(command)).revision == 1
    await SQLiteCurrentSchemaPreparation(database).execute()

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT connector_id, connector_kind, state, description, revision "
            "FROM connector_capability_description_overrides ORDER BY revision"
        ).fetchall() == [
            (command.key.connector_id, "sdk", "overridden", command.description, 1),
            ("legacy-system", "native", "system", None, 4),
            ("legacy-override", "downstream_mcp", "overridden", "Kept description", 8),
        ]


@pytest.mark.asyncio
async def test_sdk_submission_without_authored_description_is_unavailable_after_schema_preparation(tmp_path: Path) -> None:
    path = tmp_path / "legacy-sdk.sqlite"
    earlier = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    await earlier.ensure_schema((*SDK_CONNECTOR_DRAFT_TABLES, MANAGED_CONNECTOR_TABLE))
    receipt = await _shared_draft(earlier)
    connector_id = uuid4()
    async with earlier.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=ManagedConnectorRow(
            draft_id=str(receipt.draft_id), connector_id=str(connector_id), revision_id=str(receipt.revision_id),
            source_sha256=receipt.source_sha256, profile_id="offline", status="inactive",
            declared_connector_id="legacy", display_name="Legacy connector",
            description="Ordinary description is not an authored capability description",
            configuration_schema_json='{"type":"object","properties":{},"additionalProperties":false}',
        )))

    with closing(sqlite3.connect(path)) as connection, connection:
        restore_predecessor_tables(connection)
    upgraded = await _prepared_database(path)
    with pytest.raises(ManagedCatalogUnavailable):
        await DatabaseManagedCapabilityDescriptionReader(upgraded).read(connector_id)


@pytest.mark.asyncio
async def test_schema_preparation_preserves_sdk_data_but_never_infers_missing_inventory(tmp_path: Path) -> None:
    path = tmp_path / "legacy-sdk.sqlite"
    earlier = create_unpooled_sqlite_database(str(path), create_parent_dirs=True)
    await earlier.ensure_schema((*SDK_CONNECTOR_DRAFT_TABLES, MANAGED_CONNECTOR_TABLE, MANAGED_CAPABILITY_DESCRIPTION_TABLE))
    receipt = await _shared_draft(earlier)
    connector_id = uuid4()
    connector = ManagedConnectorRow(
        draft_id=str(receipt.draft_id), connector_id=str(connector_id), revision_id=str(receipt.revision_id),
        source_sha256=receipt.source_sha256, profile_id="offline", status="inactive",
        declared_connector_id="legacy", display_name="Legacy connector", description="An offline connector",
        configuration_schema_json='{"type":"object","properties":{},"additionalProperties":false}',
    )
    description = ManagedCapabilityDescriptionRow(connector_id=str(connector_id), description="Read local records")
    async with earlier.session(mode=TransactionMode.SERIALIZED_WRITE) as session:
        assert await session.insert(MANAGED_CONNECTOR_TABLE, InsertCommand(row=connector))
        assert await session.insert(MANAGED_CAPABILITY_DESCRIPTION_TABLE, InsertCommand(row=description))

    with closing(sqlite3.connect(path)) as connection, connection:
        restore_predecessor_tables(connection)
    upgraded = await _prepared_database(path)
    async with upgraded.read_session() as session:
        assert await read_managed_connector(session, connector_id) == connector
        assert (await read_pinned_revision(session, receipt)).source == "legacy source"
    assert await DatabaseManagedCapabilityDescriptionReader(upgraded).read(connector_id) == description.description
    reader = DatabasePinnedSdkSourceReader(upgraded)
    with pytest.raises(PinnedSdkSourceUnavailable):
        await reader.read_pinned_targets(connector_id)
    with pytest.raises(PinnedSdkSourceUnavailable):
        await reader.read_pinned_bundle(connector_id)


@pytest.mark.parametrize(
    "kind,state,description,revision",
    [
        ("unknown", "system", None, 1),
        ("native", "unknown", None, 1),
        ("native", "system", None, 0),
        ("native", "system", None, -1),
        ("native", "system", "unexpected", 1),
        ("native", "overridden", None, 1),
        ("native", "overridden", "", 1),
        ("native", "overridden", "   ", 1),
        ("native", "overridden", "a" * 301, 1),
    ],
)
@pytest.mark.asyncio
async def test_description_override_schema_rejects_invalid_states(
    tmp_path: Path, kind: str, state: str, description: Optional[str], revision: int,
) -> None:
    path = tmp_path / "invalid-descriptions.sqlite"
    await _prepared_database(path)
    statement = (
        "INSERT INTO connector_capability_description_overrides "
        "(connector_id, connector_kind, state, description, revision) VALUES (?, ?, ?, ?, ?)"
    )
    valid = [("system", "native", "system", None, 1), ("overridden", "downstream_mcp", "overridden", "a" * 300, 2)]
    with closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.executemany(statement, valid)
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute(statement, ("invalid", kind, state, description, revision))
        stored = connection.execute(
            "SELECT connector_id, connector_kind, state, description, revision "
            "FROM connector_capability_description_overrides ORDER BY revision"
        ).fetchall()
    assert stored == valid
