import json
from hashlib import sha256

import pytest
from pydantic import SecretStr

from tests.umbod.infrastructure.persistence.migrations.conftest import Upgrade
from umbod.core.administrator import AdministratorAccess
from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.agent_tokens import (
    AgentCredentialStatus,
    AgentGroupNotFound,
    InvalidAgentCredential,
    RotateAgentCredential,
    create_agent_credential_service,
)
from umbod.core.agent_tokens.store import DatabaseAgentCredentialStore, read_agent_in_session
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.groups import GroupInstance
from umbod.core.persistence.runtime import PersistenceStartupError

pytestmark = pytest.mark.asyncio

_CURRENT = "a" * 32
_STALE = "b" * 32
_ADMIN = AdministratorPrincipal(memberships=("admins",))


def _bearer(agent_id: str) -> SecretStr:
    return SecretStr(f"umbod_agent_v1_{agent_id}_{'A' * 43}")


def _legacy_record(
    agent_id: str, instance_id: str, status: str, removed: bool
) -> tuple[str, str, str, str, bool]:
    metadata = json.dumps({
        "agent_id": agent_id,
        "display_name": " Legacy ",
        "group_id": "ops",
        "credential_id": "d" * 32,
        "expires_at": "2000-01-01T00:00:00Z" if status == "expired" else None,
        "status": status,
    })
    digest = sha256(_bearer(agent_id).get_secret_value().encode()).hexdigest()
    return agent_id, metadata, instance_id, digest, removed


async def test_upgrade_preserves_legacy_authority_and_tombstones(upgrade: Upgrade) -> None:
    await upgrade.prepare(12)
    await upgrade.insert("mcp_permission_groups", "ops", "Ops", "", 1, _CURRENT)
    records = (
        _legacy_record("1" * 32, _CURRENT, "active", False),
        _legacy_record("2" * 32, _CURRENT, "revoked", False),
        _legacy_record("3" * 32, _CURRENT, "expired", False),
        _legacy_record("4" * 32, _CURRENT, "revoked", True),
        _legacy_record("5" * 32, _STALE, "active", False),
    )
    for record in records:
        await upgrade.insert("agent_credentials", *record)

    assert [step.version for step in await upgrade.apply()] == [13, 14, 15, 16]
    assert await upgrade.apply() == ()
    assert await upgrade.query("SELECT * FROM mcp_capability_grant_revisions") == []
    assert await upgrade.query(
        "SELECT instance_id FROM mcp_permission_group_instance_reservations ORDER BY instance_id"
    ) == [(_CURRENT,), (_STALE,)]
    service = create_agent_credential_service(upgrade.database, AdministratorAccess("admins"), registry=DEFAULT_TARGET_REGISTRY)
    store = DatabaseAgentCredentialStore(upgrade.database, registry=DEFAULT_TARGET_REGISTRY)
    for agent_id, metadata, instance_id, digest, removed in records:
        record = await store.find(agent_id)
        assert record is not None
        before = json.loads(metadata)
        membership = GroupInstance(group_id=before.pop("group_id"), instance_id=instance_id)
        assert record.metadata.model_dump(mode="json") == {
            **before, "revision": 1, "memberships": [membership.model_dump()],
        }
        assert record.digest == digest and record.removed is removed
        async with upgrade.database.read_session() as session:
            assert await read_agent_in_session(session, agent_id) == (None if removed else record)
        if record.metadata.status is AgentCredentialStatus.ACTIVE and instance_id == _CURRENT:
            identity = await service.verify_for_public_mcp(_bearer(agent_id))
            assert identity.credential_id == before["credential_id"]
        else:
            with pytest.raises(InvalidAgentCredential):
                await service.verify_for_public_mcp(_bearer(agent_id))

    with pytest.raises(AgentGroupNotFound):
        await service.rotate(_ADMIN, RotateAgentCredential(agent_id="5" * 32, expires_at=None))


async def test_invalid_binding_rolls_back_credential_changes_and_history(upgrade: Upgrade) -> None:
    await upgrade.prepare(12)
    valid = _legacy_record("1" * 32, _CURRENT, "active", False)
    invalid = _legacy_record("2" * 32, "", "active", False)
    for record in (valid, invalid):
        await upgrade.insert("agent_credentials", *record)

    with pytest.raises(PersistenceStartupError, match="Invalid legacy agent credential"):
        await upgrade.apply()

    assert await upgrade.query("SELECT MAX(version) FROM __umbod_migrations") == [(12,)]
    assert await upgrade.query("SELECT * FROM agent_credentials ORDER BY agent_id") == [valid, invalid]
    await upgrade.query("UPDATE agent_credentials SET group_instance_id = %s WHERE agent_id = %s", _STALE, invalid[0])
    assert [step.version for step in await upgrade.apply()] == [13, 14, 15, 16]
