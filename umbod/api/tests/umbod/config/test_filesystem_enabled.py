import pytest
from pydantic import ValidationError
from pytest import MonkeyPatch

from umbod.config import (
    AppConfig,
    FilesystemRuntimeConfig,
    InMemoryFilesystemContentConfig,
    LocalFilesystemContentConfig,
    OperatorSettings,
    build_app_config,
    inspect_app_config,
    safe_app_config_dump,
)

_INVALID_CONTENT_SETTINGS = (
    {"UMBOD_FILESYSTEM_CONTENT_BACKEND": "tape"},
    {"UMBOD_FILESYSTEM_CONTENT_DIRECTORY": "   "},
    {"UMBOD_FILESYSTEM_S3_BUCKET": "bucket-without-s3-backend"},
    {"UMBOD_FILESYSTEM_S3_ADDRESSING_STYLE": "diagonal"},
    {"UMBOD_FILESYSTEM_CONTENT_BACKEND": "s3"},
    {"UMBOD_FILESYSTEM_CONTENT_BACKEND": "s3", "UMBOD_FILESYSTEM_S3_ENDPOINT_URL": "not a url"},
)


def _inspected_filesystem(config: AppConfig) -> dict[str, object]:
    (group,) = [group for group in inspect_app_config(config).groups if group.id == "filesystem"]
    return {entry.variable: entry.value for entry in group.entries}


def test_filesystem_is_enabled_by_default() -> None:
    operator = OperatorSettings(_env_file=None)

    assert operator.filesystem_enabled is True
    assert FilesystemRuntimeConfig().enabled is True
    assert AppConfig().filesystem.enabled is True
    assert build_app_config(operator).filesystem.enabled is True
    assert isinstance(build_app_config(operator).filesystem.content, LocalFilesystemContentConfig)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("true", True), ("1", True), ("on", True), ("false", False), ("0", False), ("off", False)],
)
def test_operator_reads_filesystem_enabled_from_environment(
    monkeypatch: MonkeyPatch, value: str, expected: bool,
) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", value)

    config = build_app_config(OperatorSettings(_env_file=None))

    assert config.filesystem.enabled is expected


@pytest.mark.parametrize("value", ["", "maybe", "2"])
def test_operator_rejects_non_boolean_filesystem_enabled(monkeypatch: MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", value)

    with pytest.raises(ValidationError, match="filesystem_enabled"):
        OperatorSettings(_env_file=None)


def test_runtime_filesystem_enabled_must_be_a_boolean() -> None:
    with pytest.raises(ValidationError, match="enabled"):
        FilesystemRuntimeConfig(enabled="false")


@pytest.mark.parametrize("content_settings", _INVALID_CONTENT_SETTINGS)
def test_enabled_filesystem_rejects_invalid_content_settings(
    monkeypatch: MonkeyPatch, content_settings: dict[str, str],
) -> None:
    for name, value in content_settings.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError):
        build_app_config(OperatorSettings(_env_file=None))


@pytest.mark.parametrize("content_settings", [{}, *_INVALID_CONTENT_SETTINGS])
def test_disabled_filesystem_neither_needs_nor_validates_content_settings(
    monkeypatch: MonkeyPatch, content_settings: dict[str, str],
) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", "false")
    for name, value in content_settings.items():
        monkeypatch.setenv(name, value)

    config = build_app_config(OperatorSettings(_env_file=None))

    assert config.filesystem.enabled is False
    assert config.filesystem.content == InMemoryFilesystemContentConfig()


def test_disabled_filesystem_ignores_content_settings_passed_directly() -> None:
    operator = OperatorSettings(
        _env_file=None,
        filesystem_enabled=False,
        filesystem_content_backend="s3",
        filesystem_s3_bucket="",
        filesystem_content_directory="/srv/files",
    )

    assert build_app_config(operator).filesystem.content == InMemoryFilesystemContentConfig()


def test_disabled_filesystem_does_not_select_content_storage(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", "false")
    monkeypatch.setenv("UMBOD_FILESYSTEM_CONTENT_BACKEND", "s3")
    monkeypatch.setenv("UMBOD_FILESYSTEM_S3_BUCKET", "configured-bucket")
    monkeypatch.setenv("UMBOD_FILESYSTEM_CONTENT_DIRECTORY", "/srv/files")

    config = build_app_config(OperatorSettings(_env_file=None))

    assert config.filesystem.content == InMemoryFilesystemContentConfig()
    assert "configured-bucket" not in config.model_dump_json()
    assert "/srv/files" not in config.model_dump_json()


def test_disabling_the_filesystem_keeps_other_filesystem_limits_validated(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", "false")
    monkeypatch.setenv("UMBOD_FILESYSTEM_PREVIEW_MAX_BYTES", "0")

    with pytest.raises(ValidationError, match="filesystem_preview_max_bytes"):
        OperatorSettings(_env_file=None)


@pytest.mark.parametrize("enabled", [True, False])
def test_inspection_reports_whether_the_filesystem_is_enabled(monkeypatch: MonkeyPatch, enabled: bool) -> None:
    monkeypatch.setenv("UMBOD_FILESYSTEM_ENABLED", str(enabled).lower())
    config = build_app_config(OperatorSettings(_env_file=None))

    assert _inspected_filesystem(config)["UMBOD_FILESYSTEM_ENABLED"] is enabled
    assert safe_app_config_dump(config)["filesystem"]["enabled"] is enabled
