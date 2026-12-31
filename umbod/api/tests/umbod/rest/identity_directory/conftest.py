import json
import urllib.request
from collections.abc import Iterator
from io import BytesIO
from time import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from tests.persistence_runtime import create_inmemory_runtime
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

ISSUER = "https://identity.example.com/"


@pytest.fixture
def observation_settings() -> APISettings:
    return APISettings(
        runtime={"profile": "production", "auth": "auth0"},
        rest={"metrics_enabled": False},
        connector_store={"type": "inmemory"},
        admin_authentication={
            "mode": "jwt",
            "environment": "production",
            "jwks_url": ISSUER + "jwks",
            "membership_claim": "admins",
            "required_membership": "admin",
        },
        mcp={"permission_group_claim": "permissions"},
        oidc={"issuer_url": ISSUER, "audience": "umbod-api", "client_id": "web-client"},
        user_profile={"mode": "id_token"},
    )


@pytest.fixture
def observation_factories(observation_settings: APISettings) -> ConnectorApiDependencyFactories:
    return ConnectorApiDependencyFactories.from_settings(observation_settings, create_inmemory_runtime())


@pytest.fixture
def client(
    observation_factories: ConnectorApiDependencyFactories,
    signing_key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    public_key = json.loads(
        jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key())
    )
    public_key["kid"] = "trusted"
    jwks = json.dumps({"keys": [public_key]}).encode()

    class JwksOpener:
        def open(self, request: urllib.request.Request, *, timeout: float) -> BytesIO:
            return BytesIO(jwks)

    def build_opener(
        *handlers: urllib.request.BaseHandler | type[urllib.request.BaseHandler],
    ) -> JwksOpener:
        return JwksOpener()

    monkeypatch.setattr(urllib.request, "build_opener", build_opener)
    with TestClient(create_app_with_dependency_factories(observation_factories)) as transport:
        yield transport


@pytest.fixture
def auth_headers(signing_key: rsa.RSAPrivateKey) -> dict[str, str]:
    claims = {
        "iss": ISSUER,
        "aud": "umbod-api",
        "sub": "user",
        "admins": ["admin"],
        "exp": int(time()) + 600,
    }
    return {
        "Authorization": "Bearer "
        + jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": "trusted"})
    }
