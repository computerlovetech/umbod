import json
from uuid import UUID

import pytest

from tests.support.skill_grant_persistence import group_skill_caller, preview_skills
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.umbod.infrastructure.persistence.migrations.conftest import Upgrade
from umbod.core.group_grants import AgentGrantTarget
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, ManagedCredential
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.publications import DatabasePublishedSkillReader
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore

pytestmark = pytest.mark.asyncio

_INSTANCE = "b" * 32
_IDENTITY = ManagedCredential(AgentGrantTarget(kind="agent", agent_id=_INSTANCE), "c" * 32, "umbod:mcp")
_CALLER = group_skill_caller("team")
_ARTIFACT = ("group", _INSTANCE, "artifact", '{"kind":"artifact","name":"A"}', "read")


async def _legacy_assignment(upgrade: Upgrade) -> UUID:
    source = await configure_skill_source(upgrade.database)
    await preview_skills(
        DatabaseSkillSnapshotStore(upgrade.database, registry=DEFAULT_TARGET_REGISTRY),
        source,
        "approved",
        "triage",
        "other",
    )
    await upgrade.query(
        "INSERT INTO skill_published_snapshots "
        "SELECT source_id, configuration_version, 1, snapshot FROM skill_pending_snapshots "
        "WHERE source_id = %s", str(source.id),
    )
    await upgrade.insert("skill_group_grants", str(source.id), "triage", _INSTANCE)
    return source.id


async def _prepare(upgrade: Upgrade) -> UUID:
    await upgrade.prepare(14)
    await upgrade.insert("mcp_permission_groups", "team", "Team", "", 1, _INSTANCE)
    return await _legacy_assignment(upgrade)


def _row(source_id: UUID) -> tuple[str, ...]:
    key = f'{{"kind":"skill","name":"triage","source_id":"{source_id}"}}'
    return "group", _INSTANCE, "skill", key, "use"


async def test_upgrade_preserves_group_only_access_and_collapses_exact_duplicates(
    upgrade: Upgrade,
) -> None:
    first = await _prepare(upgrade)
    second = await _legacy_assignment(upgrade)
    await upgrade.insert("explicit_grants", *_row(first))
    await upgrade.insert("explicit_grants", *_ARTIFACT)
    metadata = json.dumps(
        {
            "agent_id": _IDENTITY.target.target_id,
            "display_name": "Legacy",
            "memberships": [{"group_id": "team", "instance_id": _INSTANCE}],
            "revision": 7,
            "credential_id": _IDENTITY.credential_id,
            "expires_at": None,
            "status": "active",
        }
    )
    await upgrade.insert("agent_credentials", _INSTANCE, metadata, "a" * 64, False)
    await upgrade.insert(
        "mcp_capability_grants", "agent", _INSTANCE, "C", "tool", "Résumé ", "d" * 32
    )
    await upgrade.insert(
        "mcp_capability_grants", "group", "team", "C", "tool", "Résumé ", "e" * 32
    )
    await upgrade.insert("mcp_capability_grant_revisions", "agent", _INSTANCE, 42)
    preserved = {
        table: await upgrade.query(f"SELECT * FROM {table} ORDER BY 1")
        for table in (
            "agent_credentials",
            "mcp_capability_grants",
            "mcp_capability_grant_revisions",
        )
    }

    assert [step.version for step in await upgrade.apply()] == [15, 16]
    for _ in range(2):
        assert await upgrade.apply() == ()
        assert "skill_group_grants" not in await upgrade.table_names()
        assert await upgrade.query(
            "SELECT * FROM explicit_grants ORDER BY resource_key"
        ) == sorted([(*_ARTIFACT, ""), (*_row(first), str(first)), (*_row(second), str(second))], key=lambda row: row[3])
        for table, rows in preserved.items():
            assert await upgrade.query(f"SELECT * FROM {table} ORDER BY 1") == rows
        reader = DatabasePublishedSkillReader(upgrade.database, registry=DEFAULT_TARGET_REGISTRY)
        visible = await reader.list_for_caller(_CALLER)
        assert [(item.source_id, item.skill.name) for item in visible] == [
            (source_id, "triage") for source_id in sorted((first, second))
        ]
        assert await reader.list_for_credential(_IDENTITY) == ()


@pytest.mark.parametrize("version", [0, 14])
async def test_current_schema_accepts_new_kinds_in_all_three_grant_tables(
    upgrade: Upgrade, version: int
) -> None:
    await upgrade.prepare(version)
    await upgrade.apply()
    await upgrade.insert("explicit_grants", "service_test", *_ARTIFACT[1:], "")
    await upgrade.insert(
        "mcp_capability_grants",
        "service_test",
        _INSTANCE,
        "C",
        "tool",
        "read",
        "a" * 32,
    )
    await upgrade.insert("mcp_capability_grant_revisions", "service_test", _INSTANCE, 1)
    assert await upgrade.apply() == ()


@pytest.mark.parametrize(
    "corrupt",
    [
        "UPDATE skill_group_grants SET skill_name = 'Bad name'",
        "UPDATE skill_group_grants SET skill_name = 'not-published'",
        "UPDATE skill_group_grants SET group_instance_id = 'team'",
        "UPDATE skill_group_grants SET source_id = 'malformed'",
        "DELETE FROM mcp_permission_groups",
        "DELETE FROM skill_sources",
        "DELETE FROM skill_published_snapshots",
        "UPDATE skill_published_snapshots SET snapshot = '{}'",
    ],
)
async def test_malformed_or_orphan_skill_aborts_upgrade(
    upgrade: Upgrade, corrupt: str
) -> None:
    await _prepare(upgrade)
    await upgrade.query(corrupt)
    legacy = await upgrade.query("SELECT * FROM skill_group_grants")
    with pytest.raises(PersistenceStartupError, match="Invalid legacy skill grant"):
        await upgrade.apply()
    assert await upgrade.query("SELECT MAX(version) FROM __umbod_migrations") == [(14,)]
    assert await upgrade.query("SELECT * FROM skill_group_grants") == legacy
    assert await upgrade.query("SELECT * FROM explicit_grants") == []


@pytest.mark.parametrize(
    ("kind", "key", "action"),
    [
        ("skill", '{"kind":"skill","name":"other","source_id":"%s"}', "use"),
        ("domain_opt_in", '{"domain":"skills","kind":"domain_opt_in"}', "enable"),
    ],
)
async def test_inert_assignments_roll_back_copy_and_schema_changes(
    upgrade: Upgrade, kind: str, key: str, action: str
) -> None:
    source_id = await _prepare(upgrade)
    collision = ("agent", _INSTANCE, kind, key.replace("%s", str(source_id)), action)
    await upgrade.insert("explicit_grants", *collision)
    history = await upgrade.query("SELECT * FROM __umbod_migrations ORDER BY version")
    with pytest.raises(
        PersistenceStartupError, match="Conflicting or incomplete skill grants"
    ):
        await upgrade.apply()
    assert await upgrade.query("SELECT * FROM explicit_grants") == [collision]
    assert await upgrade.query("SELECT * FROM skill_group_grants") == [
        (str(source_id), "triage", _INSTANCE)
    ]
    assert (
        await upgrade.query("SELECT * FROM __umbod_migrations ORDER BY version")
        == history
    )
    await upgrade.query("DELETE FROM explicit_grants")
    assert [step.version for step in await upgrade.apply()] == [15, 16]
    assert await upgrade.query("SELECT * FROM explicit_grants") == [(*_row(source_id), str(source_id))]


async def test_reopen_rejects_remaining_two_kind_check(upgrade: Upgrade) -> None:
    await upgrade.apply()
    await upgrade.query("DROP TABLE mcp_capability_grants")
    await upgrade.query(
        "CREATE TABLE mcp_capability_grants ("
        "target_kind TEXT NOT NULL CHECK (target_kind IN ('group', 'agent')), "
        "target_id TEXT NOT NULL, connector_id TEXT NOT NULL, capability_kind TEXT NOT NULL, "
        "capability_key TEXT NOT NULL, grant_id TEXT NOT NULL, "
        "PRIMARY KEY (target_kind, target_id, connector_id, capability_kind, capability_key))"
    )
    with pytest.raises(
        (PersistenceStartupError, ValueError), match="grant constraints"
    ):
        await upgrade.apply()


async def test_reopen_rejects_resurrected_legacy_skill_table(upgrade: Upgrade) -> None:
    await upgrade.apply()
    await upgrade.query("CREATE TABLE skill_group_grants (sentinel TEXT)")
    with pytest.raises(PersistenceStartupError, match="Unexpected legacy grant table"):
        await upgrade.apply()
