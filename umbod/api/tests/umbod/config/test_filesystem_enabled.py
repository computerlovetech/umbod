from pathlib import Path

import pytest
from pydantic import ValidationError
from pytest import MonkeyPatch

from umbod.config import (
    AppConfig,
    InMemoryFilesystemContentConfig,
    LocalFilesystemContentConfig,
    OperatorSettings,
    build_app_config,
    inspect_app_config,
    safe_app_config_dump,
)

_INVALID_CONTENT_SETTINGS = {
    "UMBOD_FILESYSTEM_CONTENT_BACKEND": "tape",
    "UMBOD_FILESYSTEM_CONTENT_DIRECTORY": " ",
    "UMBOD_FILESYSTEM_S3_BUCKET": "Not A Bucket",
    "UMBOD_FILESYSTEM_S3_REGION": "two words",
    "UMBOD_FILESYSTEM_S3_ENDPOINT_URL": "ftp://user:secret@storage.example.test/?query",
    "UMBOD_FILESYSTEM_S3_PREFIX": "../escape",
    "UMBOD_FILESYSTEM_S3_ADDRESSING_STYLE": "diagonal",
}


def _inspected_filesystem(config: AppConfig) -> dict[str, object]:
    return {
        entry.variable: entry.value
        for group in inspect_app_config(config).groups
        if group.id == "filesystem"
        for entry in group.entries
    }


def test_filesystem_is_enabled_when_the_setting_is_absent(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.delenv("UMBOD_FILESYSTEM_ENABLED", raising=False)

    config = build_app_config(OperatorSettings(_env_file=None))

    assert AppConfig().filesystem.enabled is True
    assert config.filesystem.enabled is True
    assert isinstance(config.filesystem.content, LocalFilesystemContentConfig)
    assert _inspected_filesystem(config)["UMBOD_FILESYSTEM_ENABLED"] is True
    assert safe_app_config_dump(config)["filesystem"]["enabled"] is True


@pytest.mark.parametrize(("value", "enabled"), [
    ("true", True), ("1", True), ("on", True), ("false", False), ("0", False), ("off", False),
])
def test_filesystem_setting_parses_boolean_environment_values(
    monkeypatch: MonkeyPatch, value: str, enabled: bool,
) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", value)

    config = build_app_config(OperatorSettings(_env_file=None))

    assert config.filesystem.enabled is enabled


def test_filesystem_setting_rejects_non_boolean_values(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", "sometimes")

    with pytest.raises(ValidationError, match="filesystem_enabled"):
        OperatorSettings(_env_file=None)


def test_disabled_filesystem_needs_no_content_settings(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", "false")

    config = build_app_config(OperatorSettings(_env_file=None))

    assert config.filesystem.enabled is False
    assert config.filesystem.content == InMemoryFilesystemContentConfig()


def test_disabled_filesystem_does_not_validate_content_settings(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", "false")
    for variable, value in _INVALID_CONTENT_SETTINGS.items():
        monkeypatch.setenv(variable, value)

    config = build_app_config(OperatorSettings(_env_file=None))

    assert config.filesystem.enabled is False
    assert config.filesystem.content == InMemoryFilesystemContentConfig()


def test_disabled_filesystem_ignores_a_valid_s3_content_backend(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", "false")
    monkeypatch.setenv("UMBOD_FILESYSTEM_CONTENT_BACKEND", "s3")
    monkeypatch.setenv("UMBOD_FILESYSTEM_S3_BUCKET", "dormant-bucket")

    config = build_app_config(OperatorSettings(_env_file=None))

    assert config.filesystem.content == InMemoryFilesystemContentConfig()


def test_disabled_filesystem_reads_the_setting_from_an_environment_file(
    tmp_path: Path, monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.delenv("UMBOD_FILESYSTEM_ENABLED", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "UMBOD_FILESYSTEM_ENABLED=false\nUMBOD_FILESYSTEM_CONTENT_BACKEND=tape\n", encoding="utf-8",
    )

    config = build_app_config(OperatorSettings(_env_file=str(env_file)))

    assert config.filesystem.enabled is False


@pytest.mark.parametrize("variable", sorted(_INVALID_CONTENT_SETTINGS))
def test_enabled_filesystem_still_validates_content_settings(
    monkeypatch: MonkeyPatch, variable: str,
) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", "true")
    if variable.startswith("UMBOD_FILESYSTEM_S3_"):
        monkeypatch.setenv("UMBOD_FILESYSTEM_CONTENT_BACKEND", "s3")
        monkeypatch.setenv("UMBOD_FILESYSTEM_S3_BUCKET", "valid-bucket")
    monkeypatch.setenv(variable, _INVALID_CONTENT_SETTINGS[variable])

    with pytest.raises(ValidationError):
        build_app_config(OperatorSettings(_env_file=None))


def test_configuration_inspection_reports_a_disabled_filesystem(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", "false")

    config = build_app_config(OperatorSettings(_env_file=None))

    assert _inspected_filesystem(config)["UMBOD_FILESYSTEM_ENABLED"] is False
    assert safe_app_config_dump(config)["filesystem"]["enabled"] is False
