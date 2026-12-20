import pytest
from pydantic import ValidationError

from umbod.config import McpConfig, load_app_config_without_env_file
from umbod.core.tool_exposure import ExposureMode


def test_tool_exposure_defaults_to_direct(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UMBOD_TOOL_EXPOSURE_DEFAULT_MODE", raising=False)

    assert McpConfig().tool_exposure_default_mode == "direct"
    assert load_app_config_without_env_file().mcp.tool_exposure_default_mode == "direct"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("direct", "direct"),
        ("Direct", "direct"),
        ("deferred", "deferred"),
        ("code_mode", "code_mode"),
    ],
)
def test_tool_exposure_mode_from_environment(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: ExposureMode
) -> None:
    monkeypatch.setenv("UMBOD_TOOL_EXPOSURE_DEFAULT_MODE", raw)

    assert load_app_config_without_env_file().mcp.tool_exposure_default_mode == expected


def test_unknown_tool_exposure_mode_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("UMBOD_TOOL_EXPOSURE_DEFAULT_MODE", "invalid")

    with pytest.raises(ValidationError, match="tool_exposure_default_mode"):
        load_app_config_without_env_file()
