import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from typer.testing import CliRunner

from umbod.cli.main import app


@pytest.fixture
def database_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in tuple(os.environ):
        if name.upper().startswith("UMBOD_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "new store" / "data #1.sqlite3"
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "test-root")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", "sqlite")
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_SQLITE_PATH", str(path))
    return path


def test_status_lists_pending_revisions_without_creating_a_database(
    database_path: Path,
) -> None:
    runner = CliRunner()
    result = runner.invoke(app, ["migrate", "status"])
    assert result.exit_code == 0, result.output
    assert "pending 1 sqlite_application_baseline" in result.output
    assert runner.invoke(app, ["migrate", "status", "--check"]).exit_code == 3
    assert not database_path.parent.exists()


def test_explicit_application_is_idempotent_and_visible_to_status(
    database_path: Path,
) -> None:
    runner = CliRunner()
    first = runner.invoke(app, ["migrate", "apply"])
    assert first.exit_code == 0, first.output
    assert "applied 1 sqlite_application_baseline" in first.output
    assert database_path.is_file()
    status = runner.invoke(app, ["migrate", "status", "--check"])
    assert status.exit_code == 0, status.output
    assert "applied=16 pending=0" in status.output
    assert "applied 16 sqlite_grant_scopes" in status.output
    assert "applied 15 sqlite_skill_grants" in status.output
    assert "applied 14 sqlite_grant_targets" in status.output
    assert "applied 13 sqlite_agent_identities" in status.output
    assert "applied 12 sqlite_filesystem_directory_boundaries" in status.output
    assert "applied 11 sqlite_messaging_webhooks" in status.output
    assert "applied 10 sqlite_sdk_connectors" in status.output
    assert "applied 9 sqlite_capability_grant_ids" in status.output
    assert "applied 8 sqlite_installed_connectors" in status.output
    assert "applied 1 sqlite_application_baseline" in status.output
    assert "applied 5 sqlite_personal_tool_catalogue" in status.output
    assert "applied 6 sqlite_connector_deletion_reviews" in status.output
    assert "applied 7 sqlite_administrator_action_reviews" in status.output
    repeated = runner.invoke(app, ["migrate", "apply"])
    assert repeated.exit_code == 0, repeated.output
    assert "applied=0" in repeated.output


def test_apply_preserves_a_relative_filename_that_looks_like_a_memory_store(
    database_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_SQLITE_PATH", "./:memory:")
    runner = CliRunner()
    result = runner.invoke(app, ["migrate", "apply"])
    assert result.exit_code == 0, result.output
    assert Path("./:memory:").is_file()
    status = runner.invoke(app, ["migrate", "status", "--check"])
    assert status.exit_code == 0, status.output
    assert "applied=16 pending=0" in status.output


def test_status_preserves_an_existing_unversioned_database(database_path: Path) -> None:
    database_path.parent.mkdir()
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute("CREATE TABLE unrelated (value TEXT)")
    original = database_path.read_bytes()
    result = CliRunner().invoke(app, ["migrate", "status"])
    assert result.exit_code == 0, result.output
    assert "pending=16" in result.output
    assert database_path.read_bytes() == original


@pytest.mark.parametrize("operation", ["status", "apply"])
def test_divergent_history_fails_without_exposing_values_or_mutating_history(
    database_path: Path,
    operation: str,
) -> None:
    runner = CliRunner()
    assert runner.invoke(app, ["migrate", "apply"]).exit_code == 0
    with closing(sqlite3.connect(database_path)) as connection, connection:
        connection.execute("UPDATE __umbod_migrations SET name = 'private_revision' WHERE version = 1")
    result = runner.invoke(app, ["migrate", operation])
    assert result.exit_code == 1
    assert "migration history" in result.stderr
    assert "private_revision" not in result.output
    with closing(sqlite3.connect(database_path)) as connection:
        assert connection.execute("SELECT name FROM __umbod_migrations WHERE version = 1").fetchall() == [
            ("private_revision",)
        ]


@pytest.mark.parametrize("operation", ["status", "apply"])
@pytest.mark.parametrize("backend", ["inmemory", "postgresql"])
def test_migration_rejects_volatile_or_invalid_configuration_without_disclosing_secrets(
    database_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    operation: str,
) -> None:
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE", backend)
    monkeypatch.setenv("UMBOD_CONNECTOR_STORE_POSTGRESQL_DSN", "sensitive-invalid-dsn")
    result = CliRunner().invoke(app, ["migrate", operation])
    assert result.exit_code == 2, result.output
    assert "sensitive-invalid-dsn" not in result.output
    assert not database_path.exists()
