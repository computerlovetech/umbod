import asyncio
import json
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event
from time import time
from urllib.error import URLError

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Request
from fastapi.testclient import TestClient

from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.authentication.verifiers import ProductionJwksJwtVerifier
from umbod.rest.main import create_app
from umbod.rest.user_catalogue.identity import catalogue_identity_key
from umbod.rest.settings import APISettings


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class SigningKeyFetch:
    def __init__(self) -> None:
        self.started = Event()
        self.released = Event()
        self.released.set()
        self.requests = 0
        self.timed_out = False

    def complete(self) -> None:
        self.requests += 1
        self.started.set()
        assert self.released.wait(timeout=10)
        if self.timed_out:
            raise URLError(TimeoutError())


@pytest.fixture
def signing_key_fetch() -> SigningKeyFetch:
    return SigningKeyFetch()


@pytest.fixture
def client(
    signing_key: rsa.RSAPrivateKey,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    signing_key_fetch: SigningKeyFetch,
) -> Iterator[TestClient]:
    availability = tmp_path / "availability.json"
    availability.write_text(json.dumps({"connectors": []}), encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability))
    public_key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(signing_key.public_key()))
    public_key["kid"] = "trusted-key"
    jwks = json.dumps({"keys": [public_key]}).encode("utf-8")

    class JwksOpener:
        def open(self, request: urllib.request.Request, *, timeout: float) -> BytesIO:
            assert request.get_full_url() == settings.admin_authentication.jwks_url
            assert timeout == 3.0
            signing_key_fetch.complete()
            return BytesIO(jwks)

    def build_opener(
        *handlers: urllib.request.BaseHandler | type[urllib.request.BaseHandler],
    ) -> JwksOpener:
        return JwksOpener()

    monkeypatch.setattr(urllib.request, "build_opener", build_opener)
    settings = APISettings(
        runtime={"profile": "production", "auth": "auth0"},
        rest={"metrics_enabled": False},
        admin_authentication={"mode": "jwt", "environment": "production", "jwt_header_name": "X-Auth-Request-Access-Token", "jwks_url": "https://identity.example.com/jwks"},
        oidc={"issuer_url": "https://identity.example.com/", "audience": "umbod-api"},
    )
    app = create_app(settings, [])

    @app.get("/api/probe")
    def probe(request: Request) -> dict[str, object]:
        return get_caller_context(request).model_dump(mode="json")

    with TestClient(app) as transport:
        yield transport


def _token(signing_key: rsa.RSAPrivateKey, issuer: str, audience: str) -> str:
    return jwt.encode({"iss": issuer, "aud": audience, "sub": "admin-123", "email": "admin@example.com", "groups": ["umbod-admins"], "exp": int(time()) + 600}, signing_key, algorithm="RS256", headers={"kid": "trusted-key"})


def test_unrelated_health_request_completes_while_signing_keys_are_loading(
    client: TestClient, signing_key: rsa.RSAPrivateKey, signing_key_fetch: SigningKeyFetch,
) -> None:
    signing_key_fetch.released.clear()
    headers = {"Authorization": "Bearer " + _token(signing_key, "https://identity.example.com/", "umbod-api")}
    with ThreadPoolExecutor(max_workers=3) as executor:
        first = executor.submit(client.get, "/api/probe", headers=headers)
        try:
            assert signing_key_fetch.started.wait(timeout=2)
            second = executor.submit(client.get, "/api/probe", headers=headers)
            health = executor.submit(client.get, "/api/system/health")
            assert health.result(timeout=2).status_code == 200
            assert not first.done()
        finally:
            signing_key_fetch.released.set()
        assert first.result(timeout=2).status_code == 200
        assert second.result(timeout=2).status_code == 200
    assert signing_key_fetch.requests == 1


@pytest.mark.anyio
async def test_cancelling_a_request_keeps_the_worker_slot_until_verification_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verifier = ProductionJwksJwtVerifier("https://identity.example.com/jwks", "issuer", "audience")
    loop = asyncio.get_running_loop()
    first_started = asyncio.Event()
    second_started = asyncio.Event()
    release_first = Event()

    def verify(token: str) -> JwtClaims:
        if token == "first":
            loop.call_soon_threadsafe(first_started.set)
            assert release_first.wait(timeout=5)
        else:
            loop.call_soon_threadsafe(second_started.set)
        return JwtClaims(claims={"sub": token})

    monkeypatch.setattr(verifier, "verify", verify)
    first = asyncio.create_task(verifier.verify_async("first"))
    try:
        await asyncio.wait_for(first_started.wait(), timeout=2)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        second = asyncio.create_task(verifier.verify_async("second"))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(second_started.wait(), timeout=0.2)
    finally:
        release_first.set()
    assert (await asyncio.wait_for(second, timeout=2)).claims == {"sub": "second"}


def test_signing_key_fetch_timeout_fails_closed(
    client: TestClient, signing_key: rsa.RSAPrivateKey, signing_key_fetch: SigningKeyFetch,
) -> None:
    signing_key_fetch.timed_out = True
    headers = {"Authorization": "Bearer " + _token(signing_key, "https://identity.example.com/", "umbod-api")}
    response = client.get("/api/probe", headers=headers)
    assert response.status_code == 401
    assert response.json() == {"detail": "Unauthorized"}


_PROTECTED_PATHS = ("/api/admin/groups", "/api/me/profile")


def _assert_unauthorized(
    client: TestClient, subtests: pytest.Subtests, headers: dict[str, str], paths: tuple[str, ...],
) -> None:
    for path in paths:
        with subtests.test(path=path):
            assert client.get(path, headers=headers).status_code == 401


@pytest.mark.parametrize("issuer,audience,status", [
    ("https://identity.example.com/", "umbod-api", 200),
    ("https://attacker.example.com/", "umbod-api", 401),
    ("https://identity.example.com/", "web-client-id", 401),
])
@pytest.mark.parametrize("header", ["Authorization", "X-Auth-Request-Access-Token"])
def test_production_requires_configured_issuer_and_audience(
    client: TestClient, signing_key: rsa.RSAPrivateKey, issuer: str, audience: str,
    status: int, header: str, subtests: pytest.Subtests,
) -> None:
    headers = {header: "Bearer " + _token(signing_key, issuer, audience)}
    for path in _PROTECTED_PATHS:
        with subtests.test(path=path):
            response = client.get(path, headers=headers)
            assert response.status_code == status
            if status == 200 and path == "/api/me/profile":
                assert response.json()["user"]["id"] == "admin-123"
                assert response.json()["capabilities"] == {"administration": True}
            elif status == 200:
                assert response.json() == {"groups": []}


@pytest.mark.parametrize("forwarded", ["invalid", ""])
def test_invalid_selected_forwarded_token_does_not_fall_back_to_bearer(
    client: TestClient, signing_key: rsa.RSAPrivateKey, forwarded: str, subtests: pytest.Subtests,
) -> None:
    headers = {
        "X-Auth-Request-Access-Token": forwarded,
        "Authorization": "Bearer " + _token(signing_key, "https://identity.example.com/", "umbod-api"),
    }
    _assert_unauthorized(client, subtests, headers, (*_PROTECTED_PATHS, "/api/probe", "/api/me/docs"))


@pytest.mark.parametrize("profile", [{}, {"email": None}, {"email": 123}])
@pytest.mark.parametrize("header", ["Authorization", "X-Auth-Request-Access-Token"])
def test_verified_production_profile_without_email(
    client: TestClient, signing_key: rsa.RSAPrivateKey, profile: dict[str, object], header: str
) -> None:
    claims = {
        "iss": "https://identity.example.com/", "aud": "umbod-api", "sub": "admin-123",
        "groups": ["umbod-admins"], "exp": int(time()) + 600, **profile,
    }
    token = jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": "trusted-key"})
    response = client.get("/api/me/profile", headers={header: "Bearer " + token})
    assert response.status_code == 200
    assert response.json() == {
        "identity_key": catalogue_identity_key(claims),
        "user": {"id": "admin-123", "email": None, "name": "unknown", "picture": None},
        "capabilities": {"administration": True},
    }


@pytest.mark.parametrize("changes", [
    {"exp": int(time()) - 60},
    {"iss": "https://attacker.example.com/"},
    {"aud": "web-client-id"},
    {"sub": None},
    {"sub": 123},
])
def test_invalid_production_token_without_email_remains_unauthorized(
    client: TestClient, signing_key: rsa.RSAPrivateKey, changes: dict[str, object], subtests: pytest.Subtests
) -> None:
    claims = {"iss": "https://identity.example.com/", "aud": "umbod-api", "sub": "admin-123", "groups": ["umbod-admins"], "exp": int(time()) + 600, **changes}
    headers = {"Authorization": "Bearer " + jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": "trusted-key"})}
    _assert_unauthorized(client, subtests, headers, _PROTECTED_PATHS)


def test_production_missing_subject_without_email_is_unauthorized(
    client: TestClient, signing_key: rsa.RSAPrivateKey, subtests: pytest.Subtests
) -> None:
    claims = {"iss": "https://identity.example.com/", "aud": "umbod-api", "groups": ["umbod-admins"], "exp": int(time()) + 600}
    headers = {"Authorization": "Bearer " + jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": "trusted-key"})}
    _assert_unauthorized(client, subtests, headers, _PROTECTED_PATHS)


def test_current_user_openapi_requires_nullable_email(client: TestClient, signing_key: rsa.RSAPrivateKey) -> None:
    response = client.get("/api/me/openapi.json", headers={
        "Authorization": "Bearer " + _token(signing_key, "https://identity.example.com/", "umbod-api")
    })
    assert response.status_code == 200
    assert "/profile" in response.json()["paths"]
    schema = response.json()["components"]["schemas"]["CurrentUserResponse"]
    assert "email" in schema["required"]
    assert schema["properties"]["email"]["anyOf"] == [{"type": "string"}, {"type": "null"}]
    assert "default" not in schema["properties"]["email"]


def test_wrong_signature_without_email_is_unauthorized(client: TestClient, subtests: pytest.Subtests) -> None:
    attacker_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claims = {"iss": "https://identity.example.com/", "aud": "umbod-api", "sub": "admin-123", "groups": ["umbod-admins"], "exp": int(time()) + 600}
    headers = {"Authorization": "Bearer " + jwt.encode(claims, attacker_key, algorithm="RS256", headers={"kid": "trusted-key"})}
    _assert_unauthorized(client, subtests, headers, _PROTECTED_PATHS)


def test_non_admin_without_email_has_profile_but_administration_remains_forbidden(client: TestClient, signing_key: rsa.RSAPrivateKey) -> None:
    claims = {"iss": "https://identity.example.com/", "aud": "umbod-api", "sub": "admin-123", "groups": ["members"], "exp": int(time()) + 600}
    headers = {"Authorization": "Bearer " + jwt.encode(claims, signing_key, algorithm="RS256", headers={"kid": "trusted-key"})}
    response = client.get("/api/me/profile", headers=headers)
    assert response.status_code == 200
    assert response.json()["user"]["id"] == "admin-123"
    assert response.json()["user"]["email"] is None
    assert response.json()["capabilities"] == {"administration": False}
    assert client.get("/api/admin/groups", headers=headers).status_code == 403


def test_forwarded_access_token_takes_precedence_over_wrong_audience_id_token(
    client: TestClient, signing_key: rsa.RSAPrivateKey, subtests: pytest.Subtests
) -> None:
    headers = {
        "X-Auth-Request-Access-Token": _token(signing_key, "https://identity.example.com/", "umbod-api"),
        "Authorization": "Bearer " + _token(signing_key, "https://identity.example.com/", "web-client-id"),
    }
    for path in _PROTECTED_PATHS:
        with subtests.test(path=path):
            assert client.get(path, headers=headers).status_code == 200


@pytest.mark.parametrize("issuer,audience", [("", "umbod-api"), ("https://identity.example.com/", "")])
def test_production_admin_configuration_requires_issuer_and_audience(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, issuer: str, audience: str
) -> None:
    availability = tmp_path / "availability.json"
    availability.write_text(json.dumps({"connectors": []}), encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(availability))
    settings = APISettings(admin_authentication={"mode": "jwt", "environment": "production"}, oidc={"issuer_url": issuer, "audience": audience})
    with pytest.raises(ValueError, match="issuer and audience"):
        create_app(settings, [])


@pytest.mark.parametrize("path", ["/api/probe", "/api/me/docs", "/api/me/filesystem/browse"])
def test_production_shared_boundary_rejects_missing_credentials_and_forged_local_identity(
    client: TestClient, path: str,
) -> None:
    forged = json.dumps({"signature": "trusted", "claims": {
        "iss": "urn:umbod:local", "sub": "test-user", "groups": ["umbod-admins"],
        "authentication": "upstream_verified",
    }})
    for headers in ({}, {"Authorization": "Bearer " + forged, "X-Umbod-Issuer": "urn:umbod:local"}):
        response = client.get(path, headers=headers)
        assert response.status_code == 401
        assert response.headers["cache-control"] == "no-store"


def test_production_root_caller_retains_real_issuer_and_provenance(
    client: TestClient, signing_key: rsa.RSAPrivateKey,
) -> None:
    token = _token(signing_key, "https://identity.example.com/", "umbod-api")
    response = client.get("/api/probe", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200
    assert response.json() == {
        "authentication": "upstream_verified",
        "subject": {"issuer": {"value": "https://identity.example.com/"}, "subject": "admin-123"},
    }
    assert client.get("/api/me/docs", headers={"Authorization": "Bearer " + token}).status_code == 200
