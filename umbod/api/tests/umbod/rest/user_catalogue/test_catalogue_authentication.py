
import pytest
from fastapi.testclient import TestClient

from umbod.config import AppConfig
from umbod.rest.main import create_app


@pytest.mark.parametrize("profile,auth,expected", [
    ("local", "simulation", 200),
    ("local", "auth0", 401),
])
def test_tokenless_catalogue_simulation_is_limited_to_local_simulation(
    profile: str, auth: str, expected: int,
) -> None:
    settings = AppConfig(
        runtime={"profile": profile, "auth": auth},
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={"mode": "simulation"},
        personal_connections={"enabled": False},
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/me/connectors")
        assert response.status_code == expected
        assert response.headers["cache-control"] == "no-store"
