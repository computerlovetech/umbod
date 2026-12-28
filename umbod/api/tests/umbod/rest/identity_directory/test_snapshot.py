from collections.abc import AsyncIterator
from time import monotonic

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from umbod.core.callers import (
    AuthenticationProvenance,
    CallerContext,
    DeclaredIssuer,
    SubjectIdentity,
)
from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.identity_directory.deps import capture_observation
from umbod.rest.settings import APISettings
from umbod.rest.users.jwks import CachedSigningKeyResolver, JwksSigningKeySetSource
from umbod.rest.users.id_token import OidcIdTokenUserProfileProvider
from umbod.rest.users.profiles import UserProfileInput


def personal_app(client: TestClient) -> FastAPI:
    for route in client.app.routes:
        if isinstance(route, Mount) and route.path == "/api/me":
            assert isinstance(route.app, FastAPI)
            return route.app
    raise AssertionError("Personal app not mounted")


def verified_caller() -> CallerContext:
    return CallerContext(
        authentication=AuthenticationProvenance.UPSTREAM_VERIFIED,
        subject=SubjectIdentity(
            issuer=DeclaredIssuer(value="https://identity.example.com/"),
            subject="subject",
        ),
    )


@pytest_asyncio.fixture
async def factories(observation_settings: APISettings) -> AsyncIterator[ConnectorApiDependencyFactories]:
    runtime = create_inmemory_runtime()
    try:
        yield ConnectorApiDependencyFactories.from_settings(observation_settings, runtime)
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_snapshot_does_not_retain_mutable_claims_or_request(
    factories: ConnectorApiDependencyFactories,
) -> None:
    groups = ["original"]
    raw: dict[str, object] = {
        "iss": "https://identity.example.com/",
        "sub": "subject",
        "permissions": groups,
        "name": "Original",
        "email": "original@example.test",
    }
    observation = await capture_observation(
        Request({"type": "http", "headers": []}), verified_caller(), JwtClaims(claims=raw), factories
    )
    groups.append("injected")
    raw["name"] = "Changed"
    raw["email"] = "changed@example.test"

    assert observation is not None
    assert observation.groups == ("original",)
    assert observation.name == "Original"
    assert observation.email == "original@example.test"
    assert set(observation.model_dump()) == {
        "issuer",
        "subject",
        "claim",
        "groups",
        "name",
        "email",
        "email_verification",
        "observed_at",
    }


def _access_claims() -> JwtClaims:
    return JwtClaims(
        claims={
            "iss": "https://identity.example.com/",
            "sub": "subject",
            "permissions": ["access"],
            "name": "Access",
        }
    )


@pytest.mark.asyncio
async def test_unexpected_profile_error_is_not_treated_as_token_rejection(
    factories: ConnectorApiDependencyFactories, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(
        self: OidcIdTokenUserProfileProvider, profile_input: UserProfileInput,
    ) -> JwtClaims:
        raise RuntimeError("profile provider defect")

    monkeypatch.setattr(OidcIdTokenUserProfileProvider, "resolve_claims", fail)
    request = Request({"type": "http", "headers": [(b"x-auth-request-id-token", b"provided")]})
    source = JwksSigningKeySetSource(factories.settings.admin_authentication.jwks_url, 3.0)
    request.state.profile_signing_key_resolver = CachedSigningKeyResolver(source, monotonic, 300.0, 5.0)
    with pytest.raises(RuntimeError, match="profile provider defect"):
        await capture_observation(request, verified_caller(), _access_claims(), factories)


@pytest.mark.parametrize(
    "provenance",
    [
        AuthenticationProvenance.DEPLOYMENT_AUTHENTICATED,
        AuthenticationProvenance.LOCAL_SIMULATION,
        AuthenticationProvenance.LOCAL_SEMANTIC,
    ],
)
def test_production_gate_rejects_unverified_provenance(
    client: TestClient,
    auth_headers: dict[str, str],
    provenance: AuthenticationProvenance,
) -> None:
    def unverified_caller() -> CallerContext:
        return verified_caller().model_copy(update={"authentication": provenance})

    personal_app(client).dependency_overrides[get_caller_context] = unverified_caller
    assert (
        client.post("/api/me/identity-observations", headers=auth_headers).status_code
        == 401
    )
    assert (
        client.get("/api/admin/identity-directory/users", headers=auth_headers).json()[
            "users"
        ]
        == []
    )
