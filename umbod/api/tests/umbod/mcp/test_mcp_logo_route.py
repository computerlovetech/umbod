from importlib.resources import files

import pytest
from starlette.testclient import TestClient

from umbod.mcp.settings import MCPAppSettings
from tests.mcp_fixtures import create_test_mcp_http_app


@pytest.mark.usefixtures("mcp_connector_deployment")
def test_public_app_serves_logo_without_authentication_but_not_private_routes() -> None:
    settings = MCPAppSettings(_env_file=None)

    with TestClient(create_test_mcp_http_app(settings)) as client:
        response = client.get("/assets/logo.png")
        assets = client.get("/assets/")
        metrics = client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == files("umbod.mcp").joinpath("assets", "logo.png").read_bytes()
    assert assets.status_code == 404
    assert metrics.status_code == 404
