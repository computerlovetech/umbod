from uuid import UUID

import pytest

from tests.support.skill_grant_persistence import preview_skills, publish_skills
from tests.support.skill_snapshot_persistence import configure_skill_source
from tests.umbod.infrastructure.persistence.migrations.conftest import Upgrade
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY, GrantTargetNotFound
from umbod.core.persistence import PersistenceDecodingError
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills import PublishedSkillSnapshot, SkillImportConflict
from umbod.core.skills.grant_cleanup import source_grants
from umbod.core.skills.snapshot_store import DatabaseSkillSnapshotStore

pytestmark = pytest.mark.asyncio

_TARGET = "b" * 32
_SOURCE = UUID("aaaa0000-0000-0000-0000-000000000001")
_OTHER = UUID("aaaa0000-0000-0000-0000-000000000002")


def _skill(source: UUID) -> str:
    return f'{{"kind":"skill","name":"orphan","source_id":"{source}"}}'


async def test_v15_backfills_unpublished_and_custom_grants_without_authorizing_them(
    upgrade: Upgrade,
) -> None:
    await upgrade.prepare(15)
    expected = [
        ("agent", _TARGET, "domain_opt_in", '{"domain":"skills","kind":"domain_opt_in"}', "enable", ""),
        ("agent", _TARGET, "skill", _skill(_SOURCE), "use", str(_SOURCE)),
        ("group", _TARGET, "skill", _skill(_SOURCE), "use", str(_SOURCE)),
        ("service_test", _TARGET, "skill", _skill(_OTHER), "use", str(_OTHER)),
    ]
    for row in reversed(expected):
        await upgrade.insert("explicit_grants", *row[:-1])

    assert [step.version for step in await upgrade.apply()] == [16]
    assert await upgrade.apply() == ()
    assert await upgrade.query("SELECT * FROM explicit_grants ORDER BY target_kind, resource_kind") == expected
    async with upgrade.database.read_session() as session:
        grants = await source_grants(session, _SOURCE, registry=DEFAULT_TARGET_REGISTRY)
        assert [grant.target.kind for grant in grants] == ["agent", "group"]
        with pytest.raises(GrantTargetNotFound):
            await source_grants(session, _OTHER, registry=DEFAULT_TARGET_REGISTRY)


@pytest.mark.parametrize(
    "invalid_key",
    [
        _skill(_SOURCE).replace(str(_SOURCE), _SOURCE.hex),
        _skill(_SOURCE).replace("orphan", "Bad name"),
        _skill(_SOURCE).replace('"name":', '"name":"first","name":'),
        _skill(_SOURCE).replace("skill", "artifact"),
    ],
)
async def test_invalid_v15_scope_rolls_back_rows_and_schema(upgrade: Upgrade, invalid_key: str) -> None:
    await upgrade.prepare(15)
    original = [
        ("agent", _TARGET, "skill", _skill(_OTHER), "use"),
        ("group", _TARGET, "skill", invalid_key, "use"),
    ]
    for row in original:
        await upgrade.insert("explicit_grants", *row)
    with pytest.raises(PersistenceStartupError, match="Invalid explicit grant identity"):
        await upgrade.apply()
    assert await upgrade.query("SELECT MAX(version) FROM __umbod_migrations") == [(15,)]
    assert await upgrade.query("SELECT * FROM explicit_grants ORDER BY target_kind") == original
    await upgrade.query("DELETE FROM explicit_grants WHERE target_kind = 'group'")
    assert [step.version for step in await upgrade.apply()] == [16]


async def test_v16_failure_restores_v14_tables_and_revision(upgrade: Upgrade) -> None:
    await upgrade.prepare(14)
    invalid = ("group", _TARGET, "artifact", '{"kind":"other"}', "read")
    await upgrade.insert("explicit_grants", *invalid)
    with pytest.raises(PersistenceStartupError, match="Invalid explicit grant identity"):
        await upgrade.apply()
    assert await upgrade.query("SELECT MAX(version) FROM __umbod_migrations") == [(14,)]
    assert "skill_group_grants" in await upgrade.table_names()
    assert await upgrade.query("SELECT * FROM explicit_grants") == [invalid]
    await upgrade.query("DELETE FROM explicit_grants")
    assert [step.version for step in await upgrade.apply()] == [15, 16]


async def test_scoped_read_rejects_mismatched_key_only_in_selected_rows(upgrade: Upgrade) -> None:
    await upgrade.apply()
    await upgrade.insert("explicit_grants", "group", _TARGET, "skill", _skill(_SOURCE), "use", str(_OTHER))
    await upgrade.insert("explicit_grants", "agent", _TARGET, "skill", _skill(_SOURCE), "use", str(_SOURCE))
    async with upgrade.database.read_session() as session:
        grants = await source_grants(session, _SOURCE, registry=DEFAULT_TARGET_REGISTRY)
        assert [grant.target.kind for grant in grants] == ["agent"]
        with pytest.raises(PersistenceDecodingError):
            await source_grants(session, _OTHER, registry=DEFAULT_TARGET_REGISTRY)


async def test_malformed_selected_grant_blocks_publication_without_losing_candidate(
    upgrade: Upgrade,
) -> None:
    await upgrade.apply()
    source = await configure_skill_source(upgrade.database)
    store = DatabaseSkillSnapshotStore(upgrade.database, registry=DEFAULT_TARGET_REGISTRY)
    await publish_skills(store, source, "first", "orphan")
    pending = await preview_skills(store, source, "second", "replacement")
    scope = str(source.id)
    previous = await store.read_source_state(scope)
    await upgrade.insert("explicit_grants", "group", _TARGET, "skill", "{}", "use", scope)

    assert await store.approve_candidate(scope, pending.candidate_id) is SkillImportConflict.STORAGE_UNAVAILABLE
    assert await store.read_source_state(scope) == previous
    assert await upgrade.query("SELECT resource_key FROM explicit_grants") == [("{}",)]
    await upgrade.query("UPDATE explicit_grants SET resource_key = %s", _skill(source.id))
    assert isinstance(await store.approve_candidate(scope, pending.candidate_id), PublishedSkillSnapshot)
    assert await upgrade.query("SELECT * FROM explicit_grants") == []


async def test_rare_source_uses_required_index_and_reopen_rejects_its_loss(upgrade: Upgrade) -> None:
    await upgrade.apply()
    await upgrade.query(
        "WITH RECURSIVE inventory(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM inventory WHERE n < 3000), "
        "sources(id) AS (SELECT '00000000-0000-0000-0000-' || CAST(100000000000 + n AS TEXT) FROM inventory) "
        "INSERT INTO explicit_grants "
        "SELECT 'group', %s, 'skill', %s || id || %s, 'use', id FROM sources",
        _TARGET, *_skill(_SOURCE).split(str(_SOURCE)),
    )
    await upgrade.insert("explicit_grants", "group", _TARGET, "skill", _skill(_SOURCE), "use", str(_SOURCE))
    await upgrade.query("ANALYZE explicit_grants")
    if upgrade.backend == "sqlite":
        explain, index = "EXPLAIN QUERY PLAN", "explicit_grants_scope_idx"
    else:
        explain, index = "EXPLAIN (ANALYZE, BUFFERS)", "__umbod_explicit_grant_scope"
    plan = await upgrade.query(
        f"{explain} SELECT * FROM explicit_grants WHERE resource_kind = %s AND resource_scope = %s",
        "skill", str(_SOURCE),
    )
    assert index in str(plan)
    await upgrade.query(f"DROP INDEX {index}")
    with pytest.raises((PersistenceStartupError, ValueError), match="index"):
        await upgrade.apply()
