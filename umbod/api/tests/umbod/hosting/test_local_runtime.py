from pathlib import Path

from pytest import MonkeyPatch

from umbod.hosting.local_runtime import configure_local_runtime


def test_local_runtime_ignores_ambient_deployment_settings(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("UMBOD_OTLP_ENABLED=true\n", encoding="utf-8")
    monkeypatch.setenv("UMBOD_PROFILE", "production")
    monkeypatch.setenv("UMBOD_PUBLIC_SITE_ORIGIN", "https://shared.example.com")

    settings = configure_local_runtime(tmp_path / "state", ui_port=28000, mcp_port=28001)

    assert settings.runtime.auth == "dev"
    assert settings.endpoints.site_base_url == "http://127.0.0.1:28000"
    assert settings.endpoints.mcp_base_url == "http://127.0.0.1:28001"
    assert not settings.otlp_receiver.enabled
    assert not settings.rest.metrics_enabled
    assert not settings.mcp.metrics_enabled
    assert not settings.feature_toggles.mcp_administrator_enabled


def test_local_runtime_reuses_its_secret_across_restarts(tmp_path: Path) -> None:
    first = configure_local_runtime(tmp_path, ui_port=28000, mcp_port=28001)
    restarted = configure_local_runtime(tmp_path, ui_port=28000, mcp_port=28001)

    assert first.connector_security.approval_state_key
    assert first.connector_security.approval_state_key == restarted.connector_security.approval_state_key
