import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.infrastructure.persistence.sqlite.migration_commands import SQLiteMigrations


@pytest.fixture
def v1_database(tmp_path: Path) -> Path:
    path = tmp_path / "v1.sqlite"
    snapshot = Path(__file__).parents[1] / "fixtures/v1/sqlite.sql"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(snapshot.read_text())
    return path


@pytest.mark.asyncio
async def test_sqlite_v1_upgrade_preserves_data_and_history(v1_database: Path) -> None:
    commands = SQLiteMigrations(str(v1_database))
    before = await commands.status()
    assert [revision.version for revision in before.applied] == [1]
    assert [revision.name for revision in before.pending] == [
        "sqlite_filesystem_parent_name",
        "sqlite_subscription_grants",
        "sqlite_skill_source_setups",
        "sqlite_personal_tool_catalogue",
        "sqlite_connector_deletion_reviews",
        "sqlite_administrator_action_reviews",
        "sqlite_installed_connectors",
        "sqlite_capability_grant_ids",
        "sqlite_sdk_connectors",
        "sqlite_messaging_webhooks",
        "sqlite_filesystem_directory_boundaries",
        "sqlite_agent_identities",
        "sqlite_grant_targets",
        "sqlite_skill_grants",
        "sqlite_grant_scopes",
    ]
    with closing(sqlite3.connect(v1_database)) as connection:
        with connection:
            connection.execute(
                "INSERT INTO mcp_group_capability_permissions VALUES "
                "('engineering', 'alpha', 'tool', 'echo'), ('engineering', 'alpha', 'prompt', 'echo')"
            )
        history = connection.execute("SELECT * FROM __umbod_migrations").fetchone()
        assert not connection.execute(
            "PRAGMA index_info(filesystem_nodes_parent_name_idx)"
        ).fetchall()

    assert await commands.apply() == before.pending
    assert await SQLiteMigrations(str(v1_database)).apply() == ()
    assert (await commands.status()).applied == before.applied + before.pending
    with closing(sqlite3.connect(v1_database)) as connection:
        assert (
            connection.execute(
                "SELECT * FROM __umbod_migrations WHERE version=1"
            ).fetchone()
            == history
        )
        assert connection.execute(
            "SELECT * FROM messaging_subscription_grants"
        ).fetchall() == []
        assert connection.execute(
            "SELECT name FROM pragma_index_info('filesystem_nodes_parent_name_idx') ORDER BY seqno"
        ).fetchall() == [("parent_id",), ("name",)]
        assert connection.execute(
            "SELECT * FROM filesystem_nodes ORDER BY node_id"
        ).fetchall() == [
            ("a", "root", "Résumé", 7, '{"value":"one"}'),
            ("b", "other", "Résumé", 2, '{"value":"two"}'),
        ]
        grants = connection.execute(
            "SELECT capability_kind, grant_id FROM mcp_capability_grants "
            "WHERE target_kind = 'group' AND target_id = 'engineering' AND connector_id = 'alpha' AND capability_key = 'echo'"
        ).fetchall()
        assert {kind for kind, _ in grants} == {"prompt", "tool"}
        assert len({marker for _, marker in grants if len(marker) == 32}) == 2
        assert connection.execute("SELECT * FROM messaging_checkpoints").fetchall() == [
            ("worker", 42)
        ]


@pytest.mark.asyncio
async def test_sqlite_v1_failed_validation_rolls_back_index_and_history(
    v1_database: Path,
) -> None:
    commands = SQLiteMigrations(str(v1_database))
    before = await commands.status()
    with closing(sqlite3.connect(v1_database)) as connection:
        connection.execute("DROP INDEX personal_usage_events_day_idx")
    with pytest.raises(PersistenceStartupError, match="index"):
        await commands.apply()
    assert await commands.status() == before
    with closing(sqlite3.connect(v1_database)) as connection:
        assert not connection.execute(
            "PRAGMA index_info(filesystem_nodes_parent_name_idx)"
        ).fetchall()
        connection.execute(
            "CREATE INDEX personal_usage_events_day_idx ON personal_usage_events(day)"
        )
    assert await commands.apply() == before.pending
