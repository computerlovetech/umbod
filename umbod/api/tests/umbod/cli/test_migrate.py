from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from umbod.cli.main import app
from umbod.config import LocalFilesystemContentConfig, S3FilesystemContentConfig
from umbod.core.filesystem import StorageFailure


@pytest.fixture
def migration_settings(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    settings = SimpleNamespace(data_dir="/custom/data", filesystem_content_directory="/configured/source")
    monkeypatch.setattr("umbod.cli.migrate.OperatorSettings", lambda **kwargs: settings)
    return settings


@pytest.fixture
def s3_destination(monkeypatch: pytest.MonkeyPatch, migration_settings: SimpleNamespace) -> None:
    content = S3FilesystemContentConfig(
        bucket="migration-bucket", region="us-east-1", endpoint_url="",
        prefix="files", addressing_style="auto",
    )
    monkeypatch.setattr(
        "umbod.cli.migrate.build_app_config",
        lambda operator: SimpleNamespace(filesystem=SimpleNamespace(content=content)),
    )


@pytest.fixture
def configured_migration(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    migration = AsyncMock(return_value=SimpleNamespace(
        copied=2, skipped=1, planned=0, total_bytes=12,
    ))
    monkeypatch.setattr("umbod.cli.migrate.migrate_local_content", migration)
    return migration


@pytest.mark.parametrize("cli_options,directory,expected_source,dry_run", [
    pytest.param(("--source", "/data/files"), "/configured/source", "/data/files", False, id="explicit"),
    pytest.param(("--dry-run",), "/old/content", "/old/content", True, id="configured-dry-run"),
    pytest.param((), None, "/custom/data/filesystem-content", False, id="data-directory"),
])
@pytest.mark.usefixtures("s3_destination")
def test_migration_uses_selected_source_and_configured_destination(
    configured_migration: AsyncMock, migration_settings: SimpleNamespace,
    cli_options: tuple[str, ...], directory: str | None, expected_source: str, dry_run: bool,
) -> None:
    migration_settings.filesystem_content_directory = directory

    result = CliRunner().invoke(app, ["migrate", "files-to-s3", "--offline", *cli_options])

    assert result.exit_code == 0, result.output
    configured_migration.assert_awaited_once()
    assert configured_migration.await_args is not None
    options = configured_migration.await_args.kwargs
    assert options["source"] == Path(expected_source)
    assert options["target"].bucket == "migration-bucket"
    assert options["target"].prefix == "files"
    assert options["dry_run"] is dry_run
    assert "Local files retained" in result.output
    assert ("Dry run" if dry_run else "Migration complete") in result.output


def test_migration_requires_offline_acknowledgement(configured_migration: AsyncMock) -> None:
    result = CliRunner().invoke(app, ["migrate", "files-to-s3", "--source", "/data/files"])

    assert result.exit_code == 2
    assert "Stop all file writers" in result.output
    configured_migration.assert_not_awaited()


@pytest.mark.usefixtures("migration_settings")
def test_migration_rejects_local_destination(
    configured_migration: AsyncMock, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "umbod.cli.migrate.build_app_config",
        lambda operator: SimpleNamespace(filesystem=SimpleNamespace(
            content=LocalFilesystemContentConfig(directory=Path("/data/files")),
        )),
    )

    result = CliRunner().invoke(
        app, ["migrate", "files-to-s3", "--source", "/data/files", "--offline"],
    )

    assert result.exit_code == 2
    assert "configured S3" in result.output
    configured_migration.assert_not_awaited()


@pytest.mark.usefixtures("s3_destination")
def test_missing_default_source_fails_without_creating_directory(
    migration_settings: SimpleNamespace, tmp_path: Path,
) -> None:
    missing = tmp_path / "missing"
    migration_settings.data_dir = str(missing)
    migration_settings.filesystem_content_directory = None

    result = CliRunner().invoke(app, ["migrate", "files-to-s3", "--offline"])

    assert result.exit_code == 1
    assert not missing.exists()


@pytest.mark.parametrize("failure", [ValueError, StorageFailure, OSError])
@pytest.mark.usefixtures("s3_destination")
def test_migration_failure_is_nonzero_and_does_not_expose_exception(
    configured_migration: AsyncMock, failure: type[Exception],
) -> None:
    configured_migration.side_effect = failure("private credential or payload")

    result = CliRunner().invoke(
        app, ["migrate", "files-to-s3", "--source", "/data/files", "--offline"],
    )

    assert result.exit_code == 1
    assert "Migration failed" in result.output
    assert "private credential" not in result.output
