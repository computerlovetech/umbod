from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha1
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import JsonValue

from umbod.config import AppConfig
from umbod.core.network.http import (
    AsyncHttpClient,
    AsyncHttpStreamResponse,
    HttpRequest,
)
from umbod.infrastructure import OutboundHttpClientFactory
from umbod.rest.main import create_app

_CONNECTIONS = "/api/admin/skill-source-github-app-connections"
_SOURCES = "/api/admin/skill-sources"
_REPO = "https://github.com/acme/private-skills"
_REPO_API = "/repos/acme/private-skills"
_COMMIT = "a" * 40
_TREE = "b" * 40
_SKILL = b"---\nname: build\ndescription: Build things\n---\nbody\n"
_BLOB_SHA = sha1(
    f"blob {len(_SKILL)}\0".encode() + _SKILL, usedforsecurity=False
).hexdigest()
_TOKEN = "fixture-github-installation-token"


class GitHubInstallation:
    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.token_requests = 0

    def send(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/app/installations/33/access_tokens":
            return self._issue_token(request)
        if request.headers.get("authorization") != f"Bearer {_TOKEN}":
            return httpx.Response(401)
        if path == f"{_REPO_API}/git/blobs/{_BLOB_SHA}":
            return httpx.Response(200, content=_SKILL)
        responses: dict[str, JsonValue] = {
            _REPO_API: {"id": 11, "private": True},
            f"{_REPO_API}/commits/main": {
                "sha": _COMMIT,
                "commit": {"tree": {"sha": _TREE}},
            },
            f"{_REPO_API}/git/trees/{_TREE}": {
                "sha": _TREE,
                "truncated": False,
                "tree": [
                    {
                        "path": "SKILL.md",
                        "type": "blob",
                        "mode": "100644",
                        "sha": _BLOB_SHA,
                        "size": len(_SKILL),
                    }
                ],
            },
        }
        return httpx.Response(200, json=responses[path])

    def _issue_token(self, request: httpx.Request) -> httpx.Response:
        self.token_requests += 1
        try:
            jwt.decode(
                request.headers["authorization"].removeprefix("Bearer "),
                self.key.public_key(),
                algorithms=["RS256"],
                issuer="22",
            )
        except jwt.InvalidTokenError:
            return httpx.Response(401)
        return httpx.Response(
            201,
            json={
                "token": _TOKEN,
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                "permissions": {"contents": "read"},
                "repositories": [{"id": 11}],
            },
        )


def _pem(key: rsa.RSAPrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()


class GitHubResponse:
    def __init__(self, response: httpx.Response) -> None:
        self.status_code = response.status_code
        self.headers = response.headers
        self._content = response.content

    async def aiter_bytes(self) -> AsyncIterator[bytes]:
        yield self._content


class GitHubHttpClient:
    def __init__(self, installation: GitHubInstallation) -> None:
        self._installation = installation

    @asynccontextmanager
    async def stream(
        self, request: HttpRequest
    ) -> AsyncIterator[AsyncHttpStreamResponse]:
        yield GitHubResponse(
            self._installation.send(
                httpx.Request(request.method, request.url, headers=request.headers)
            )
        )

    async def aclose(self) -> None:
        pass


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHubInstallation:
    installation = GitHubInstallation()

    def create_client(_factory: OutboundHttpClientFactory) -> AsyncHttpClient:
        return GitHubHttpClient(installation)

    monkeypatch.setattr(OutboundHttpClientFactory, "create", create_client)
    return installation


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AppConfig:
    deployment = tmp_path / "deployment.json"
    deployment.write_text('{"connectors": []}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    return AppConfig(
        admin_authentication={"mode": "simulation", "simulated_admin": True},
        connector_store={
            "type": "sqlite",
            "sqlite_path": str(tmp_path / "umbod.sqlite3"),
        },
        oauth_storage={
            "directory": str(tmp_path / "secrets"),
            "encryption_key": Fernet.generate_key().decode(),
        },
    )


@pytest.fixture
def client(settings: AppConfig) -> Iterator[TestClient]:
    with TestClient(create_app(settings, [])) as client:
        yield client


def _connection(private_key: str) -> dict[str, JsonValue]:
    return {
        "name": "Private skills",
        "repository_url": _REPO,
        "repository_id": 11,
        "app_id": 22,
        "installation_id": 33,
        "private_key": private_key,
    }


def _source(connection_id: str) -> dict[str, JsonValue]:
    return {
        "name": "Team skills",
        "type": "github",
        "config": {
            "repository_url": _REPO,
            "ref": "main",
            "directory": ".",
            "access": {"type": "github_app", "connection_id": connection_id},
        },
    }


def _add_connection(client: TestClient, github: GitHubInstallation) -> httpx.Response:
    response = client.post(_CONNECTIONS, json=_connection(_pem(github.key)))
    assert response.status_code == 201
    return response


def test_saved_connection_is_write_only_and_can_preview_after_restart(
    settings: AppConfig,
    github: GitHubInstallation,
) -> None:
    with TestClient(create_app(settings, [])) as client:
        created = _add_connection(client, github)
        connection = created.json()
        assert set(connection) == {
            "id",
            "name",
            "repository_url",
            "repository_id",
            "app_id",
            "installation_id",
        }
        assert created.headers["Cache-Control"] == "no-store"
        assert client.get(_CONNECTIONS).json() == {"items": [connection]}
        source = client.post(_SOURCES, json=_source(connection["id"]))
        assert source.status_code == 201
        assert source.json()["config"]["access"] == {
            "type": "github_app",
            "connection_id": connection["id"],
        }
        sync = f"{source.headers['Location']}/sync"

    with TestClient(create_app(settings, [])) as restarted:
        assert restarted.get(sync).json()["published"] == {"kind": "unpublished"}
        preview = restarted.post(
            f"{sync}/previews", json={"expected_configuration_version": 1}
        )
        assert preview.status_code == 200
        assert preview.json()["diff"]["added"] == ["build"]
        candidate_id = preview.json()["candidate_id"]
        publication = restarted.post(f"{sync}/previews/{candidate_id}/publish")
        assert publication.status_code == 200
        assert publication.json()["commit_id"] == _COMMIT
        assert github.token_requests == 3


def test_verified_rotation_replaces_key_without_changing_connection_reference(
    client: TestClient,
    github: GitHubInstallation,
) -> None:
    connection = _add_connection(client, github).json()
    endpoint = f"{_CONNECTIONS}/{connection['id']}/key"
    new_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    denied = client.put(endpoint, json={"private_key": _pem(new_key)})
    assert denied.json() == {"detail": {"code": "access_denied"}}
    assert (
        client.post(f"{_SOURCES}/validate", json=_source(connection["id"])).status_code
        == 200
    )

    github.key = new_key
    replacement = client.put(endpoint, json={"private_key": _pem(new_key)})
    assert replacement.status_code == 204
    assert client.get(_CONNECTIONS).json() == {"items": [connection]}
    assert (
        client.post(f"{_SOURCES}/validate", json=_source(connection["id"])).status_code
        == 200
    )


def test_rejected_key_is_not_saved_or_echoed(
    client: TestClient, github: GitHubInstallation
) -> None:
    probe = "unusable-private-key-probe"
    result = client.post(_CONNECTIONS, json=_connection(probe))

    assert result.status_code == 422
    assert probe not in result.text
    assert client.get(_CONNECTIONS).json() == {"items": []}
    assert github.token_requests == 0
