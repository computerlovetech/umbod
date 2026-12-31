import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import aiosqlite
import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.support.groups import delete_group
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    CreateAgent,
    InvalidAgentCredential,
    create_agent_credential_service,
    create_agent_credential_verifier,
)
from umbod.core.groups import GroupDeleted, RegisterGroup
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.sqlite import legacy_schema
from umbod.infrastructure.persistence.sqlite.migration_commands import SQLiteMigrations
from umbod.core.groups.stores import registration
from umbod.core.groups.stores.composition import create_group_management
from umbod.core.groups.stores.reads import DatabaseGroupInstanceLookup


@pytest.mark.asyncio
async def test_unversioned_group_backfill_never_reuses_a_stale_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "legacy.sqlite"
    stale = uuid4()
    async with aiosqlite.connect(path) as connection:
        await connection.executescript(
            "CREATE TABLE mcp_permission_groups (group_id TEXT PRIMARY KEY);"
            "INSERT INTO mcp_permission_groups VALUES ('agent-group');"
            "CREATE TABLE agent_credentials (agent_id TEXT PRIMARY KEY, metadata TEXT, "
            "group_instance_id TEXT, digest TEXT, removed INTEGER);"
        )
        await connection.execute(
            "INSERT INTO agent_credentials VALUES (?, ?, ?, ?, 0)",
            ("a" * 32, json.dumps({
                "agent_id": "a" * 32, "group_id": "agent-group", "credential_id": "c" * 32,
                "display_name": "Legacy", "status": "active", "expires_at": None,
            }), stale.hex, "b" * 64),
        )
        await connection.commit()
    monkeypatch.setattr(legacy_schema, "uuid4", lambda: stale)
    with pytest.raises(PersistenceStartupError, match="Cannot reuse a legacy group instance"):
        await SQLiteMigrations(str(path)).apply()


@pytest.mark.asyncio
async def test_recreated_group_from_another_runtime_does_not_revive_a_persisted_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "agent-group-binding.sqlite3"
    request = RegisterGroup(group_id="agent-group")
    administrator = AdministratorPrincipal(memberships=("administrators",))
    issuer = await prepared_sqlite_runtime(path)
    try:
        await create_group_management(issuer.database).register_group(request)
        management = create_agent_credential_service(
            issuer.database, AdministratorAccess("administrators"), registry=DEFAULT_TARGET_REGISTRY
        )
        group = await DatabaseGroupInstanceLookup(issuer.database).find_group_instance(request.group_id)
        assert group is not None
        issued = await management.create(
            administrator,
            CreateAgent(
                display_name="Build agent",
                memberships=(group,),
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            ),
        )
    finally:
        await issuer.shutdown()

    verifier = await prepared_sqlite_runtime(path)
    try:
        credentials = create_agent_credential_verifier(verifier.database, registry=DEFAULT_TARGET_REGISTRY)
        original = await credentials.verify_for_public_mcp(issued.token)
        assert original.agent_id == issued.metadata.agent_id
        remover = await prepared_sqlite_runtime(path)
        try:
            assert await delete_group(remover.database, request.group_id) == GroupDeleted()
        finally:
            await remover.shutdown()

        writer = await prepared_sqlite_runtime(path)
        try:
            replacement_id = uuid4()
            candidates = iter((UUID(hex=group.instance_id), replacement_id))
            monkeypatch.setattr(registration, "uuid4", candidates.__next__)
            await create_group_management(writer.database).register_group(request)
            replacement = await DatabaseGroupInstanceLookup(
                writer.database
            ).find_group_instance(request.group_id)
            assert (
                replacement is not None
                and replacement.instance_id == replacement_id.hex
            )
        finally:
            await writer.shutdown()

        with pytest.raises(InvalidAgentCredential):
            await credentials.verify_for_public_mcp(issued.token)
    finally:
        await verifier.shutdown()
