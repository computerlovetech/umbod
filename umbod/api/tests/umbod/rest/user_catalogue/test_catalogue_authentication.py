
import pytest
from fastapi.testclient import TestClient

from umbod.config import AppConfig
from umbod.rest.main import create_app


@pytest.mark.parametrize("profile,auth,environment,expected", [
    ("local", "simulation", "local", 200),
    ("local", "oidc", "local", 401),
])
def test_tokenless_catalogue_simulation_is_limited_to_local_simulation(
    profile: str, auth: str, environment: str, expected: int,
) -> None:
    settings = AppConfig(
        runtime={"profile": profile, "auth": auth},
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation", "environment": environment},
        personal_connections={"enabled": False},
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/me/connectors")
        assert response.status_code == expected
        assert response.headers["cache-control"] == "no-store"
