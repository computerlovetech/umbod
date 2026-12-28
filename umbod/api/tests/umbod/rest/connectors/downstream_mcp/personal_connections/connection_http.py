import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.personal_oauth_setup import enable_api_setup, install_setup_validation
from umbod.config import AppConfig
from umbod.core.connectors.downstream_mcp.connection import (
    DownstreamMcpConnectionConfiguration,
)
from umbod.core.connectors.downstream_mcp.models import CreatePersonalOAuthConnectorDefinition
from umbod.core.connectors.downstream_mcp.probe import ProbeResult
from umbod.core.permissions.domain import ConnectorPermissionUpdate, UpdateGroupPermissionsRequest
from umbod.rest.authentication.authorization import JwtClaims, JwtVerificationError
from umbod.rest.connectors.downstream_mcp.dependencies import (
    get_connector_identity_catalog,
    get_downstream_connector_creator,
    get_downstream_connector_preparation,
    get_downstream_connector_probe,
    get_downstream_connector_publisher,
    get_downstream_connector_queries,
    get_downstream_stores,
)
from umbod.rest.connectors.downstream_mcp.personal_connections.oauth_callback import CALLBACK_PATH
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories


class UserVerifier:
    def verify(self, token: str) -> JwtClaims:
        subjects = {
            "alice": {"sub": "alice", "groups": ["team"]},
            "bob": {"sub": "bob", "groups": ["team"]},
            "administrator": {"sub": "administrator", "groups": ["admins"]},
            "unmapped": {"email": "alice@example.test", "groups": ["team"]},
        }
        if token not in subjects:
            raise JwtVerificationError("Invalid token")
        return JwtClaims(claims=subjects[token])


class ForbiddenProbe:
    async def probe(
        self, configuration: DownstreamMcpConnectionConfiguration
    ) -> ProbeResult:
        raise AssertionError(
            "Personal catalogue operations must not contact downstream"
        )


@dataclass(frozen=True)
class PersonalApi:
    client: TestClient
    settings: AppConfig
    admin_headers: dict[str, str]
    connector_id: str
    personal_app: FastAPI
    factories: ConnectorApiDependencyFactories

    def headers(self, subject: str) -> dict[str, str]:
        return {"X-Access": subject}

    @property
    def url(self) -> str:
        return "/api/me/connectors/mcp/" + self.connector_id


def create_connector(client: TestClient, headers: dict[str, str], slug: str) -> str:
    response = client.post(
        "/api/admin/connectors/mcp/personal-oauth",
        headers=headers,
        json={
            "metadata": {
                "display_name": slug.title(),
                "capability_description": "Personal account capabilities",
                "public_path": "/mcp/proxies/" + slug,
            },
            "configuration": {"endpoint_url": "https://tools.example/mcp"},
        },
    )
    response.raise_for_status()
    return response.json()["connector"]["connector_id"]


async def publish_personal_connector(factories: ConnectorApiDependencyFactories, slug: str) -> str:
    stores = await get_downstream_stores(factories)
    creator = get_downstream_connector_creator(
        stores,
        get_connector_identity_catalog(stores.definitions),
        get_downstream_connector_preparation(ForbiddenProbe()),
    )
    definition, _ = await creator.create_personal_oauth(CreatePersonalOAuthConnectorDefinition(
        display_name=slug.title(),
        capability_description="Personal account capabilities",
        public_path="/mcp/proxies/" + slug,
        endpoint_url="https://tools.example/mcp",
    ))
    redirect_uri = factories.settings.endpoints.api_base_url.rstrip("/") + CALLBACK_PATH
    await install_setup_validation(stores, definition.connector_id, redirect_uri)
    queries = get_downstream_connector_queries(stores, stores.publishing)
    publisher = get_downstream_connector_publisher(factories, stores, stores.publishing, queries)
    await publisher.publish(definition.connector_id)
    return definition.connector_id


async def seed_team_connector(factories: ConnectorApiDependencyFactories, slug: str) -> str:
    connector_id = await publish_personal_connector(factories, slug)
    permissions = await factories.group_permission_store.create()
    await permissions.update_group_permissions(UpdateGroupPermissionsRequest(
        group_id="team",
        connectors=(ConnectorPermissionUpdate(connector_id, "enabled"),),
        capabilities=(),
    ))
    return connector_id


@contextmanager
def _unseeded_personal_api() -> Iterator[PersonalApi]:
    settings = AppConfig(
        connector_store={"type": "inmemory"},
        rest={"metrics_enabled": False},
        admin_authentication={
            "mode": "jwt",
            "environment": "development",
            "required_membership": "admins",
            "membership_claim": "groups",
            "jwt_header_name": "X-Access",
        },
        mcp={"permission_group_claim": "groups"},
        personal_connections={
            "enabled": True,
            "identity_namespace": "test:personal-api",
        },
    )
    factories = ConnectorApiDependencyFactories.from_settings(settings, create_inmemory_runtime())
    app = create_app_with_dependency_factories(factories, user_verifier=UserVerifier())
    admin_app = next(
        route.app for route in app.routes if getattr(route, "path", "") == "/api/admin"
    )
    personal_app = next(
        route.app for route in app.routes if getattr(route, "path", "") == "/api/me"
    )
    enable_api_setup(admin_app)
    admin_app.dependency_overrides[get_downstream_connector_probe] = ForbiddenProbe
    admin_headers = {
        "X-Access": json.dumps(
            {
                "signature": "trusted",
                "claims": {"sub": "admin", "groups": ["admins"]},
            }
        )
    }
    with TestClient(app) as client:
        yield PersonalApi(client, settings, admin_headers, str(uuid4()), personal_app, factories)


@pytest.fixture
def unseeded_personal_api() -> Iterator[PersonalApi]:
    with _unseeded_personal_api() as api:
        yield api


@pytest.fixture
def personal_api() -> Iterator[PersonalApi]:
    with _unseeded_personal_api() as api:
        connector_id = api.client.portal.call(seed_team_connector, api.factories, "personal")
        yield replace(api, connector_id=connector_id)
