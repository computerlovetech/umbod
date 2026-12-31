import json
import re
import sqlite3
from hashlib import sha256

import pytest
from psycopg.errors import DuplicateTable
from pydantic import SecretStr

from tests.umbod.infrastructure.persistence.migrations.conftest import Upgrade
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.administrator import AdministratorAccess
from umbod.core.agent_tokens import InvalidAgentCredential, create_agent_credential_service
from umbod.core.persistence.runtime import PersistenceStartupError


pytestmark = pytest.mark.asyncio

_AGENT = "a" * 32
_INSTANCE = "b" * 32
_GRANT = "c" * 32
_GROUP_REF = (" Offline ", "tool", "Résumé ")
_EXPLICIT = (_INSTANCE, "artifact", '{"collection":"A","kind":"artifact","name":"B"}', "read")
_REF = {"connector_id": _GROUP_REF[0], "capability_kind": "tool", "capability_key": _GROUP_REF[2]}
_DIRECT = json.dumps({"capabilities": [_REF]})
_EMPTY = '{"capabilities":[]}'
_OLD = {"explicit_group_grants", "mcp_group_capability_permissions", "agent_connector_grants"}
_NEW = {"explicit_grants", "mcp_capability_grants", "mcp_capability_grant_revisions"}


def _bearer(agent_id: str) -> SecretStr:
    return SecretStr(f"umbod_agent_v1_{agent_id}_{'A' * 43}")


async def _credential(upgrade: Upgrade, agent_id: str, status: str, *, removed: bool, instance: str) -> None:
    metadata = json.dumps({
        "agent_id": agent_id,
        "display_name": " Legacy ",
        "memberships": [{"group_id": _AGENT, "instance_id": instance}],
        "revision": 7,
        "credential_id": "d" * 32,
        "expires_at": "2000-01-01T00:00:00Z" if status == "expired" else None,
        "status": status,
    })
    digest = sha256(_bearer(agent_id).get_secret_value().encode()).hexdigest()
    await upgrade.insert("agent_credentials", agent_id, metadata, digest, removed)


async def _prepare(upgrade: Upgrade) -> None:
    await upgrade.prepare(13)
    await upgrade.insert("mcp_permission_groups", _AGENT, "Group", "", 1, _INSTANCE)
    await upgrade.insert("explicit_group_grants", *_EXPLICIT)
    await upgrade.insert("mcp_group_capability_permissions", _AGENT, *_GROUP_REF, _GRANT)
    await _credential(upgrade, _AGENT, "active", removed=False, instance=_INSTANCE)


async def test_v13_preserves_exact_identities_revisions_and_credentials_across_reopens(upgrade: Upgrade) -> None:
    await _prepare(upgrade)
    await upgrade.insert("agent_connector_grants", _AGENT, 8, json.dumps({
        "capabilities": [_REF, {**_REF, "capability_kind": "prompt"}],
    }))
    for digit, status, direct in (
        ("1", "revoked", _DIRECT),
        ("2", "expired", _DIRECT),
        ("3", "active", _EMPTY),
        ("4", "revoked", "discarded payload"),
    ):
        agent_id = digit * 32
        await _credential(upgrade, agent_id, status, removed=digit == "4", instance=_INSTANCE)
        await upgrade.insert("agent_connector_grants", agent_id, int(digit), direct)
    await _credential(upgrade, "5" * 32, "active", removed=False, instance="e" * 32)
    await upgrade.insert("agent_connector_grants", "5" * 32, 6, _DIRECT)
    credentials = await upgrade.query("SELECT * FROM agent_credentials ORDER BY agent_id")

    assert [step.version for step in await upgrade.apply()] == [14, 15, 16]
    tables = await upgrade.table_names()
    assert _NEW <= tables and _OLD.isdisjoint(tables)
    assert await upgrade.query("SELECT * FROM explicit_grants") == [("group", *_EXPLICIT, "")]
    assert await upgrade.query("SELECT * FROM mcp_capability_grant_revisions ORDER BY target_id") == [
        ("agent", "1" * 32, 1),
        ("agent", "2" * 32, 2),
        ("agent", "3" * 32, 3),
        ("agent", "5" * 32, 6),
        ("agent", _AGENT, 8),
    ]
    query = "SELECT * FROM mcp_capability_grants ORDER BY target_kind, target_id, capability_kind"
    rows = await upgrade.query(query)
    assert rows[-1] == ("group", _AGENT, *_GROUP_REF, _GRANT)
    assert [row[:-1] for row in rows[:-1]] == [
        ("agent", "1" * 32, *_GROUP_REF),
        ("agent", "2" * 32, *_GROUP_REF),
        ("agent", "5" * 32, *_GROUP_REF),
        ("agent", _AGENT, _GROUP_REF[0], "prompt", _GROUP_REF[2]),
        ("agent", _AGENT, *_GROUP_REF),
    ]
    assert len({row[-1] for row in rows}) == len(rows)
    assert all(isinstance(row[-1], str) and re.fullmatch("[0-9a-f]{32}", row[-1]) for row in rows)
    for _ in range(2):
        assert await upgrade.apply() == ()
        assert await upgrade.query(query) == rows
        assert await upgrade.query("SELECT * FROM agent_credentials ORDER BY agent_id") == credentials

    service = create_agent_credential_service(upgrade.database, AdministratorAccess("admins"), registry=DEFAULT_TARGET_REGISTRY)
    assert (await service.verify_for_public_mcp(_bearer(_AGENT))).agent_id == _AGENT
    for digit in "1245":
        with pytest.raises(InvalidAgentCredential):
            await service.verify_for_public_mcp(_bearer(digit * 32))


@pytest.mark.parametrize(("agent_id", "revision", "direct"), [
    (_AGENT, 8, "private-invalid-payload"),
    (_AGENT, 8, '{"capabilities":[],"capabilities":[]}'),
    (_AGENT, 8, '{"capabilities":[{"connector_id":"A","connector_id":"B","capability_kind":"tool","capability_key":"x"}]}'),
    (_AGENT, 8, json.dumps({"capabilities": [_REF, _REF]})),
    (_AGENT, 8, json.dumps({"capabilities": [{**_REF, "capability_kind": "unknown"}]})),
    (_AGENT, 8, json.dumps({"capabilities": [{**_REF, "capability_key": "*"}]})),
    (_AGENT, 8, json.dumps({"capabilities": [{**_REF, "connector_id": " "}]})),
    (_AGENT, 8, json.dumps({"capabilities": [{**_REF, "extra": False}]})),
    (_AGENT, 0, _DIRECT),
    ("9" * 32, 8, _DIRECT),
])
async def test_bad_live_assignment_rolls_back_until_corrected(
    upgrade: Upgrade, agent_id: str, revision: int, direct: str,
) -> None:
    await _prepare(upgrade)
    await upgrade.insert("agent_connector_grants", agent_id, revision, direct)
    history = await upgrade.query("SELECT * FROM __umbod_migrations ORDER BY version")
    tables = await upgrade.table_names()
    with pytest.raises(PersistenceStartupError, match=r"^Invalid legacy grant identity or assignment$"):
        await upgrade.apply()
    assert await upgrade.table_names() == tables
    assert await upgrade.query("SELECT * FROM __umbod_migrations ORDER BY version") == history
    assert await upgrade.query("SELECT * FROM agent_connector_grants") == [(agent_id, revision, direct)]
    assert await upgrade.query("SELECT * FROM explicit_group_grants") == [_EXPLICIT]
    assert await upgrade.query("SELECT * FROM mcp_group_capability_permissions") == [(_AGENT, *_GROUP_REF, _GRANT)]
    await upgrade.query("UPDATE agent_connector_grants SET agent_id = %s, revision = 8, direct = %s", _AGENT, _DIRECT)
    assert [step.version for step in await upgrade.apply()] == [14, 15, 16]
    assert await upgrade.apply() == ()


@pytest.mark.parametrize("statement", [
    "UPDATE mcp_group_capability_permissions SET grant_id = 'invalid'",
    "UPDATE explicit_group_grants SET group_instance_id = 'invalid'",
    "UPDATE explicit_group_grants SET resource_key = '{}'",
])
async def test_invalid_group_identity_blocks_copy(upgrade: Upgrade, statement: str) -> None:
    await _prepare(upgrade)
    await upgrade.query(statement)
    with pytest.raises(PersistenceStartupError, match="Invalid legacy grant identity"):
        await upgrade.apply()
    assert await upgrade.query("SELECT MAX(version) FROM __umbod_migrations") == [(13,)]
    assert _NEW.isdisjoint(await upgrade.table_names())


async def test_existing_destination_rolls_back_even_after_other_grants_are_copied(upgrade: Upgrade) -> None:
    await _prepare(upgrade)
    await upgrade.query("CREATE TABLE mcp_capability_grant_revisions (sentinel TEXT)")
    await upgrade.insert("mcp_capability_grant_revisions", "unrelated")
    before = await upgrade.table_names()
    with pytest.raises((sqlite3.OperationalError, DuplicateTable), match="already exists"):
        await upgrade.apply()
    assert await upgrade.table_names() == before
    assert await upgrade.query("SELECT MAX(version) FROM __umbod_migrations") == [(13,)]
    assert await upgrade.query("SELECT * FROM mcp_capability_grant_revisions") == [("unrelated",)]
    assert await upgrade.query("SELECT * FROM explicit_group_grants") == [_EXPLICIT]
    assert await upgrade.query("SELECT * FROM mcp_group_capability_permissions") == [(_AGENT, *_GROUP_REF, _GRANT)]


async def test_reopen_rejects_misordered_recipient_key(upgrade: Upgrade) -> None:
    await upgrade.apply()
    await upgrade.query("DROP TABLE mcp_capability_grant_revisions")
    await upgrade.query(
        "CREATE TABLE mcp_capability_grant_revisions (target_kind TEXT NOT NULL, target_id TEXT NOT NULL, "
        "revision BIGINT NOT NULL, PRIMARY KEY(target_id, target_kind))"
    )
    with pytest.raises((PersistenceStartupError, ValueError), match="incompatible primary key"):
        await upgrade.apply()


async def test_reopen_requires_the_resource_lookup_index(upgrade: Upgrade) -> None:
    await upgrade.apply()
    await upgrade.query("DROP INDEX IF EXISTS explicit_grants_resource_idx")
    await upgrade.query("DROP INDEX IF EXISTS __umbod_explicit_grant_resource")
    with pytest.raises((PersistenceStartupError, ValueError), match="index"):
        await upgrade.apply()
