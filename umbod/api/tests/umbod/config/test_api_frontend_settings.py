from pathlib import Path

import pytest

from umbod.config import load_server_app_config
from umbod.config.server_settings import ApiFrontendSettings


def test_api_frontend_reads_only_public_logout_keys_per_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UMBOD_API_WITH_FRONTEND", "false")
    monkeypatch.setenv("PUBLIC_AUTH0_DOMAIN", " login.example.org ")
    monkeypatch.setenv("PUBLIC_AUTH0_CLIENT_ID", "")
    monkeypatch.delenv("PUBLIC_LOGOUT_RETURN_URL", raising=False)
    monkeypatch.setenv("UMBOD_OIDC_CLIENT_ID", "private-client")
    monkeypatch.setenv("UMBOD_OIDC_CLIENT_SECRET", "private-secret")
    (tmp_path / ".env").write_text(
        "UMBOD_API_WITH_FRONTEND=true\n"
        "PUBLIC_AUTH0_DOMAIN=file.example.org\n"
        "PUBLIC_AUTH0_CLIENT_ID=file-client\n"
        "PUBLIC_LOGOUT_RETURN_URL=https://app.example.org/signed-out.html\n"
    )

    assert ApiFrontendSettings().model_dump() == {
        "enabled": False,
        "auth0_domain": " login.example.org ",
        "client_id": "",
        "return_to": "https://app.example.org/signed-out.html",
    }


def test_shared_server_configuration_ignores_api_only_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "server-test-secret")
    monkeypatch.setenv("UMBOD_API_WITH_FRONTEND", "not-a-boolean")
    monkeypatch.setenv("PUBLIC_AUTH0_DOMAIN", "invalid")

    assert load_server_app_config(".env").connector_store.is_durable
