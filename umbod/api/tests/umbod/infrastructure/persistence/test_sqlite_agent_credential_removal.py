from pathlib import Path

import aiosqlite
import pytest

from tests.persistence_runtime import prepared_sqlite_runtime
from tests.umbod.infrastructure.persistence.legacy_sqlite import RESTORE_UNVERSIONED_SCHEMA
from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    CreateAgent,
    DeleteAgentCredential,
    InvalidAgentCredential,
    RotateAgentCredential,
    create_agent_credential_service,
)
from umbod.core.groups import RegisterGroup
from umbod.core.groups.stores.composition import create_group_management


@pytest.mark.asyncio
async def test_agent_credential_removal_survives_sqlite_upgrade_and_restart(
    tmp_path: Path,
) -> None:
    path = tmp_path / "agent-credential-removal.sqlite3"
    access = AdministratorAccess("administrators")
    administrator = AdministratorPrincipal(memberships=("administrators",))
    group = RegisterGroup(group_id="agent-group")
    initial = await prepared_sqlite_runtime(path)
    try:
        await create_group_management(initial.database).register_group(group)
        management = create_agent_credential_service(initial.database, access)
        issued = await management.create(
            administrator,
            CreateAgent(display_name="Build agent", group_id=group.group_id, expires_at=None),
        )
        original_identity = await management.verify_for_public_mcp(issued.token)
    finally:
        await initial.shutdown()

    async with aiosqlite.connect(path) as connection:
        await connection.executescript(RESTORE_UNVERSIONED_SCHEMA)
        await connection.execute("ALTER TABLE agent_credentials DROP COLUMN removed")
        await connection.commit()

    upgraded = await prepared_sqlite_runtime(path)
    try:
        management = create_agent_credential_service(upgraded.database, access)
        assert await management.list_agents(administrator) == (issued.metadata,)
        assert await management.verify_for_public_mcp(issued.token) == original_identity
        assert await management.revoke(administrator, issued.metadata.agent_id)
        await management.delete_revoked(
            administrator,
            DeleteAgentCredential(
                agent_id=issued.metadata.agent_id,
                credential_id=issued.metadata.credential_id,
            ),
        )
    finally:
        await upgraded.shutdown()

    reopened = await prepared_sqlite_runtime(path)
    try:
        management = create_agent_credential_service(reopened.database, access)
        assert await management.list_agents(administrator) == ()
        with pytest.raises(InvalidAgentCredential):
            await management.verify_for_public_mcp(issued.token)

        replacement = await management.rotate(
            administrator,
            RotateAgentCredential(agent_id=issued.metadata.agent_id, expires_at=None),
        )

        assert replacement.metadata.credential_id != issued.metadata.credential_id
        assert replacement.metadata.display_name == issued.metadata.display_name
        assert await management.list_agents(administrator) == (replacement.metadata,)
        assert await management.verify_for_public_mcp(replacement.token) == original_identity
        with pytest.raises(InvalidAgentCredential):
            await management.verify_for_public_mcp(issued.token)
    finally:
        await reopened.shutdown()
