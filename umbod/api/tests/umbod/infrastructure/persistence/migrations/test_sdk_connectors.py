import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from psycopg import sql

from tests.umbod.infrastructure.persistence.postgresql.support import postgresql_namespace
from umbod.core.administrator.action_reviews import ActionReviews, BindingReview, Review, ReviewActor
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.sdk.installed.models import InstalledBatch, InstalledOrigin, McpOrigin, ReconcileResult
from umbod.core.connectors.sdk.installed.queries import connector_origin
from umbod.core.connectors.sdk.installed.store import DatabaseInstalledStore
from umbod.core.connectors.sdk.managed.http_authentication import SdkHttpAuthenticationKey
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.persistence import Database
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.migrations import Revision, apply_migrations
from umbod.infrastructure.persistence.postgresql import open_postgresql_database
from umbod.infrastructure.persistence.postgresql.migrations import PostgreSQLMigrationHistory
from umbod.infrastructure.persistence.postgresql.schema_preparation import migrate_postgresql_schema, postgresql_migrations
from umbod.infrastructure.persistence.sqlite.factories import create_unpooled_sqlite_database
from umbod.infrastructure.persistence.sqlite.migrations import SQLiteMigrationHistory
from umbod.infrastructure.persistence.sqlite.schema_preparation import SQLiteCurrentSchemaPreparation, sqlite_migrations


pytestmark = pytest.mark.asyncio
_CONNECTOR = "b3944b07-5123-4181-aef5-589f5f10270e"
_DRAFT = "28d46234-04bf-440e-acb4-9b80d6471f98"
_REVISION = "5682bd73-a137-4f16-af0c-0653b742cb0a"
_VERSION = "d4831f6b-b11e-42d2-b9b5-d936aa4eea01"
_PREVIOUS = "portable:" + _CONNECTOR
_CURRENT = "sdk:" + _CONNECTOR
_TIMESTAMP = "2026-03-04T05:06:07+00:00"
_SOURCE = 'name = "portable: untouched"'
_DIGEST = sha256(_SOURCE.encode()).hexdigest()
_ACTOR = {"issuer": "https://issuer.test", "subject": "portable"}
_GRANT = "d" * 32


@dataclass(frozen=True)
class Upgrade:
    database: Database
    prepare: Callable[[int], Awaitable[None]]
    apply: Callable[[], Awaitable[tuple[Revision, ...]]]
    query: Callable[..., Awaitable[list[tuple[object, ...]]]]

    async def insert(self, table: str, *values: object) -> None:
        placeholders = ", ".join("%s" for _ in values)
        await self.query(f"INSERT INTO {table} VALUES ({placeholders})", *values)


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def upgrade(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Upgrade]:
    if request.param == "sqlite":
        sqlite = create_unpooled_sqlite_database(str(tmp_path / "upgrade.db"), create_parent_dirs=True)

        async def sqlite_prepare(version: int) -> None:
            async with sqlite.schema_connection() as connection:
                await apply_migrations(SQLiteMigrationHistory(connection), sqlite_migrations(connection)[:version])

        async def sqlite_query(query: str, *values: object) -> list[tuple[object, ...]]:
            async with sqlite.schema_connection() as connection:
                async with connection.execute(query.replace("%s", "?"), values) as cursor:
                    return [tuple(row) for row in await cursor.fetchall()]

        yield Upgrade(sqlite, sqlite_prepare, SQLiteCurrentSchemaPreparation(sqlite).migrate, sqlite_query)
        return
    async with postgresql_namespace() as namespace, open_postgresql_database(namespace.dsn, schema=namespace.schema) as postgres:
        async def postgres_prepare(version: int) -> None:
            async with postgres.schema_connection() as connection:
                await apply_migrations(
                    PostgreSQLMigrationHistory(connection, namespace.schema), postgresql_migrations(connection, namespace.schema)[:version],
                )

        async def postgres_query(query: str, *values: object) -> list[tuple[object, ...]]:
            async with namespace.control.transaction():
                await namespace.control.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(namespace.schema)))
                cursor = await namespace.control.execute(sql.SQL(query), values)
                return await cursor.fetchall() if cursor.description else []

        async def postgres_apply() -> tuple[Revision, ...]:
            return await migrate_postgresql_schema(postgres, namespace.schema)

        yield Upgrade(postgres, postgres_prepare, postgres_apply, postgres_query)


@pytest.mark.parametrize("version", [7, 9])
async def test_upgrade_preserves_pins_encrypted_binding_and_grant_ownership(upgrade: Upgrade, version: int) -> None:
    await upgrade.prepare(version)
    issuer, author = ("urn:umbod:installed", "startup-reconciliation") if version == 9 else ("issuer", "author")
    await upgrade.insert("portable_connector_drafts", _DRAFT, issuer, author, _REVISION)
    if version == 7:
        await upgrade.insert("portable_connector_shared_drafts", _DRAFT)
    await upgrade.insert("portable_connector_revisions", _DRAFT, _REVISION, _SOURCE, _DIGEST)
    await upgrade.insert(
        "portable_managed_connectors", _DRAFT, _CONNECTOR, _REVISION, _DIGEST, "profile", "inactive", "sample", "Sample", "portable", "{}",
    )
    await upgrade.insert("portable_managed_active_revisions", _CONNECTOR, _REVISION, _DIGEST, "profile")
    await upgrade.insert("portable_managed_configurations", _CONNECTOR, '{"color":"portable"}')
    if version == 9:
        await upgrade.insert("portable_installed_fence", "selection", 11, _DIGEST, _DIGEST)
        await upgrade.insert("portable_installed_connectors", "sample", "Example", _DRAFT, _CONNECTOR, 11, True, "current", "", "")
    cipher = AuthenticatedTextCipher("existing-root-secret")
    destination = "https://example.test"
    encrypted = cipher.encrypt("\n".join(("portable-http-bearer", _CONNECTOR, _REVISION, "api", destination, _VERSION, "secret")))
    await upgrade.insert("portable_managed_http_authentication", _CONNECTOR, _REVISION, "api", destination, "bearer", encrypted, _VERSION)
    await upgrade.insert("connector_publication_states", _PREVIOUS, True, True, 2, _TIMESTAMP)
    await upgrade.insert("connector_capability_description_overrides", _PREVIOUS, "portable", "overridden", "portable", 5)
    await upgrade.insert("capability_activation_states", "portable", _PREVIOUS, "tool", "portable", "enabled", _TIMESTAMP)
    await upgrade.insert("connector_invocation_policies", "portable", _PREVIOUS, "portable", "ask", 3)
    await upgrade.insert("mcp_group_capability_permissions", "operators", _PREVIOUS, "tool", "portable", *((_GRANT,) if version == 9 else ()))
    await upgrade.insert("mcp_group_connector_permissions", "legacy", _PREVIOUS)
    await upgrade.insert("mcp_group_connector_permissions", "retired", "native-example")
    await upgrade.insert("connector_configurations", "native-example", "opaque", _TIMESTAMP)
    await upgrade.insert("capability_activation_states", "native", "native-example", "tool", "portable", "enabled", _TIMESTAMP)

    assert [step.version for step in await upgrade.apply()] == list(range(version + 1, 11))
    assert await upgrade.apply() == ()
    assert await upgrade.query("SELECT * FROM sdk_connector_revisions") == [(_DRAFT, _REVISION, _SOURCE, _DIGEST)]
    assert await upgrade.query("SELECT * FROM sdk_managed_active_revisions") == [(_CONNECTOR, _REVISION, _DIGEST, "profile")]
    assert await upgrade.query("SELECT * FROM sdk_managed_configurations") == [(_CONNECTOR, '{"color":"portable"}')]
    async with upgrade.database.read_session() as session:
        origin = await connector_origin(session, UUID(_CONNECTOR))
    if version == 9:
        assert isinstance(origin, InstalledOrigin) and origin.generation == 11 and origin.selected and origin.draft_id == UUID(_DRAFT)
        store = DatabaseInstalledStore(upgrade.database)
        assert await store.reconcile(InstalledBatch(11, _DIGEST, _DIGEST, ())) == ReconcileResult.UNCHANGED
        assert await store.reconcile(InstalledBatch(10, _DIGEST, _DIGEST, ())) == ReconcileResult.STALE
    else:
        assert origin is McpOrigin.MCP
    credentials = DatabaseSdkHttpAuthenticationStore(upgrade.database, cipher, bearer_encryption_available=True)
    key = SdkHttpAuthenticationKey(UUID(_CONNECTOR), UUID(_REVISION), "api")
    assert (await credentials.bearer_token_for(key, UUID(_VERSION))).get_secret_value() == "secret"
    assert await upgrade.query("SELECT * FROM connector_publication_states") == [(_CURRENT, True, True, 2, _TIMESTAMP)]
    assert await upgrade.query("SELECT * FROM connector_capability_description_overrides") == [(_CURRENT, "sdk", "overridden", "portable", 5)]
    assert await upgrade.query("SELECT * FROM connector_invocation_policies") == [("sdk", _CURRENT, "portable", "ask", 3)]
    assert await upgrade.query("SELECT * FROM capability_activation_states ORDER BY connector_kind") == [
        ("native", "native-example", "tool", "portable", "enabled", _TIMESTAMP),
        ("sdk", _CURRENT, "tool", "portable", "enabled", _TIMESTAMP),
    ]
    assert await upgrade.query("SELECT * FROM connector_configurations") == [("native-example", "opaque", _TIMESTAMP)]
    assert await upgrade.query("SELECT * FROM mcp_group_connector_permissions ORDER BY group_id") == [
        ("legacy", _CURRENT), ("retired", "native-example"),
    ]
    [(*grant, marker)] = await upgrade.query("SELECT * FROM mcp_group_capability_permissions")
    assert grant == ["operators", _CURRENT, "tool", "portable"]
    assert isinstance(marker, str) and len(marker) == 32
    if version == 9:
        assert marker == _GRANT


async def test_conflicting_reserved_permission_stops_upgrade_without_reassignment(upgrade: Upgrade) -> None:
    await upgrade.prepare(9)
    await upgrade.insert("connector_publication_states", _PREVIOUS, True, True, 2, _TIMESTAMP)
    await upgrade.insert("mcp_group_capability_permissions", "unrelated", _CURRENT, "tool", "read", _GRANT)
    with pytest.raises(PersistenceStartupError, match="conflicting"):
        await upgrade.apply()
    assert await upgrade.query("SELECT MAX(version) FROM __umbod_migrations") == [(9,)]
    assert await upgrade.query("SELECT connector_id FROM connector_publication_states") == [(_PREVIOUS,)]
    assert await upgrade.query("SELECT * FROM mcp_group_capability_permissions") == [("unrelated", _CURRENT, "tool", "read", _GRANT)]
    assert await upgrade.query("SELECT * FROM portable_connector_drafts") == []


async def test_conflicting_authoring_override_blocks_upgrade_without_choosing_a_winner(upgrade: Upgrade) -> None:
    await upgrade.prepare(9)
    original = '{"portable_connectors_enabled": false, "sdk_connectors_enabled": true}'
    await upgrade.insert("system_settings", 1, original)
    with pytest.raises(PersistenceStartupError, match="conflicting connector settings"):
        await upgrade.apply()
    assert await upgrade.query("SELECT MAX(version) FROM __umbod_migrations") == [(9,)]
    assert await upgrade.query("SELECT settings FROM system_settings") == [(original,)]


async def test_authoring_and_exposure_keys_migrate_without_changing_group_names(upgrade: Upgrade) -> None:
    await upgrade.prepare(9)
    exposure = {"revision": 8, "policy": {"mode": "direct", "groups": {"portable": {"mode": "deferred"}}}}
    settings = {
        "portable_connectors_enabled": False,
        "provider_exposure": {"connector:" + _PREVIOUS: exposure, "internal:portable-authoring": exposure},
    }
    await upgrade.insert("system_settings", 1, json.dumps(settings))
    await upgrade.apply()
    [(stored,)] = await upgrade.query("SELECT settings FROM system_settings")
    assert isinstance(stored, str)
    assert json.loads(stored) == {
        "sdk_connectors_enabled": False,
        "provider_exposure": {"connector:" + _CURRENT: exposure, "internal:sdk-authoring": exposure},
    }


@pytest.mark.parametrize("status", ["pending", "completed"])
async def test_binding_receipts_survive_but_pending_evidence_expires(upgrade: Upgrade, status: str) -> None:
    await upgrade.prepare(9)
    interaction_id = uuid4()
    completed = status == "completed"
    target = {
        "connector_id": _CONNECTOR, "active_revision_id": _REVISION, "removed": [], "updated": [], "settings": "replace",
    }
    review = {
        "interaction_id": str(interaction_id), "mechanism": "browser_review", "status": status, "expires_at": "2030-01-01T00:00:00Z",
        "consequences": ["This replaces the connector settings with the reviewed values.", "Target declarations and publication are unchanged."],
        "mutation": "completed" if completed else "not_started", "next_action": "none" if completed else "await_decision",
        "operation": "save_portable_bindings", "target": target, "receipt": {**target, "saved": True} if completed else None,
    }
    payload = {
        "purpose": "workspace_save_portable_bindings:v1", "source": "workspace", "client_id": "", "challenge_digest": "",
        "initiator": _ACTOR, "target": {**target, "generations": {}, "digest": "a" * 64}, "review": review,
        "decision": {"actor": _ACTOR, "decided_at": 1893455900, "decision": "approve"} if completed else "undecided",
    }
    await upgrade.insert("administrator_action_reviews", str(interaction_id), json.dumps(payload), 1893456000, "binding_batch:" + _CONNECTOR)
    await upgrade.apply()
    service = ActionReviews(upgrade.database, lambda: 1893455999, uuid4)
    restored = await service.inspect_binding_batch(interaction_id, ReviewActor(**_ACTOR))
    assert restored and restored.operation == "save_sdk_bindings"
    if completed:
        assert restored.status == "completed" and restored.receipt and restored.receipt.connector_id == UUID(_CONNECTOR)
    else:
        assert restored.status == "expired" and restored.receipt is None


@pytest.mark.parametrize("binding", [True, False])
async def test_completed_deletion_receipt_keeps_target_and_actor(upgrade: Upgrade, binding: bool) -> None:
    await upgrade.prepare(9)
    interaction_id = uuid4()
    connector = {"connector_kind": "portable", "connector_id": _PREVIOUS}
    if binding:
        target = {
            "connector_id": _CONNECTOR, "active_revision_id": _REVISION, "version": _VERSION, "target_id": "api", "revision": _DIGEST,
        }
        destination = {"kind": "http", "target_id": "api"}
        reviewed = {"connector": connector, "target": destination, "active_revision_id": _REVISION, "binding_version": _VERSION}
        receipt = {"connector": connector, "target": destination, "deleted": True}
        key = f"binding:{_CONNECTOR}:http:api"
        consequences = [
            "This permanently removes the saved HTTP destination and any credentials from Umbod. It does not revoke them at the provider.",
            "The connector will not be ready until all removed bindings are configured again.",
            "Target declarations and publication are unchanged.",
        ]
    else:
        reviewed = {**connector, "display_name": "portable", "personal": False, "published": True}
        target = {**reviewed, "revision": _DIGEST}
        receipt = {"connector": connector, "deleted": True}
        key = _PREVIOUS
        consequences = [
            "Access will stop and saved configuration, activation and invocation policies will be lost.",
            "This removes the managed deployment, HTTP bindings and saved authentication, not the source draft.",
        ]
    operation = "delete_portable_target_binding" if binding else "delete_connector"
    payload = {
        "purpose": f"admin_{operation}:v1", "source": "mcp", "client_id": "client", "challenge_digest": "",
        "initiator": _ACTOR, "target": target,
        "review": {
            "interaction_id": str(interaction_id), "mechanism": "browser_review", "status": "completed",
            "expires_at": "2030-01-01T00:00:00Z", "consequences": consequences, "mutation": "completed", "next_action": "none",
            "operation": operation, "target": reviewed, "receipt": receipt,
        },
        "decision": {"actor": _ACTOR, "decided_at": 1893455900, "decision": "approve"},
    }
    await upgrade.insert("administrator_action_reviews", str(interaction_id), json.dumps(payload), 1893456000, key)
    await upgrade.apply()
    restored = await ActionReviews(upgrade.database, lambda: 1893455999, uuid4).inspect(interaction_id)
    assert isinstance(restored, (Review, BindingReview)) and restored.status == "completed" and restored.receipt
    assert restored.receipt.connector.connector_id == _CURRENT and restored.receipt.connector.connector_kind == "sdk"
    [(stored,)] = await upgrade.query("SELECT payload FROM administrator_action_reviews")
    assert isinstance(stored, str) and json.loads(stored)["decision"] == payload["decision"]
