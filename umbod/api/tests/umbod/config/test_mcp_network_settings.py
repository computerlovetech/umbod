import pytest
from pydantic import ValidationError

from umbod.config import OperatorSettings, load_app_config_without_env_file


def test_mcp_allows_private_addresses_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UMBOD_MCP_REQUIRE_PUBLIC_IP", raising=False)

    assert load_app_config_without_env_file().mcp.require_public_ip is False


def test_mcp_can_require_public_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_MCP_REQUIRE_PUBLIC_IP", "true")

    assert load_app_config_without_env_file().mcp.require_public_ip is True


def test_mcp_public_address_requirement_rejects_invalid_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UMBOD_MCP_REQUIRE_PUBLIC_IP", "invalid")

    with pytest.raises(ValidationError):
        OperatorSettings(_env_file=None)
