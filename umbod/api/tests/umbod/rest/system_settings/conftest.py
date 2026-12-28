import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from tests.support.admin_applications import admin_application
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from umbod.rest.groups import router as groups_router
from umbod.rest.main import create_app
from umbod.rest.system_settings.routes import router as settings_router
from umbod.rest.settings import APISettings


class FailingReadiness:
    def __init__(self, failure: Exception) -> None:
        self._failure = failure

    async def ensure_ready(self) -> None:
        raise self._failure


def jwt_headers(subject: str, membership: str) -> dict[str, str]:
    token = json.dumps(
        {
            "signature": "trusted",
            "claims": {"sub": subject, "groups": [membership]},
        }
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def jwt_settings() -> APISettings:
    return APISettings(
        rest={"metrics_enabled": False},
        admin_authentication={
            "mode": "jwt",
            "environment": "development",
            "jwt_header_name": "Authorization",
        },
        endpoints={"site_base_url": "https://site.example.com"},
    )


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return jwt_headers("administrator", "umbod-admins")


@pytest.fixture
def member_headers() -> dict[str, str]:
    return jwt_headers("member", "umbod-users")


@pytest.fixture(scope="module")
def settings_routes(reuse_admin_routes: bool) -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(settings_router, groups_router, reuse_routes=reuse_admin_routes)


@pytest.fixture
def validation_client(settings_routes: FastApiTestApplicationFactory, jwt_settings: APISettings) -> Iterator[TestClient]:
    with TestClient(admin_application(settings_routes.create(), jwt_settings)) as transport:
        yield transport


@pytest.fixture
def client(jwt_settings: APISettings) -> Iterator[TestClient]:
    with TestClient(create_app(jwt_settings)) as transport:
        yield transport
