import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from inspect import getsource
from unittest.mock import AsyncMock
from uuid import UUID

import anyio
import pytest
from pydantic import SecretStr

from tests.support.sdk_configuration import remove_saved_binding
from tests.support.sdk_https import ControlledNetwork
from tests.umbod.infrastructure.sdk_connectors.fixtures import configuration_probe
from tests.umbod.rest.connectors.sdk.admin_http import (
    SdkAdminTarget, changes_from_form, sdk_admin_client, settings as settings,
)
from umbod.core.connectors.sdk.draft_validation import SdkDraftValidation
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, SdkConnectorDrafts
from umbod.core.connectors.sdk.installed.models import InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed import DatabaseManagedConnectorStore, ManagedConnectorReceipt, SdkConnectorSubmit
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.http_authentication import SdkHttpAuthenticationKey
from umbod.core.connectors.sdk.managed.http_authentication_store import DatabaseSdkHttpAuthenticationStore
from umbod.core.connectors.sdk.source import ConnectorSource, make_source
from umbod.core.persistence import Database
from umbod.infrastructure import open_sdk_draft_validator
from umbod.sdk_runtime import AdminSdkRuntime
from umbod.rest.settings import APISettings


_HEADERS = {"Origin": "https://site.example.com", "X-Umbod-Web-Request": "1"}
_REVIEWS = "/api/admin/action-reviews"
_TOKEN = "private-probe-credential"
_BEARER: dict[str, object] = {"authentication_type": "bearer", "origin": "https://api.example.test", "bearer_token": _TOKEN}


@dataclass(frozen=True)
class _PackageReader:
    source: ConnectorSource

    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {directory: self.source for directory in package.directories}


def _source(declaration: str) -> ConnectorSource:
    operation: dict[str, dict[str, object]] = {"health": {"method": "GET", "target": "issues", "path": ["v1", "health"]}}
    targets = {"issues": "Issues"}
    if declaration in {"headers", "unrelated_headers"}:
        target = "issues" if declaration == "headers" else "archive"
        targets[target] = "Search"
        operation["search"] = {
            "method": "GET", "target": target, "path": ["search"],
            "headers": {"X-API-Key": {"source": "token", "slot": "secret"}},
        }
    probe = 'connection_test="health",' if declaration != "absent" else ""
    entry = getsource(configuration_probe).replace(
        "http_targets={},", f"http_targets={targets!r}, http_operations={operation!r}, {probe}",
    ).replace(
        'raise RuntimeError("Configuration check must not run for the inactive fixture")',
        "return ConfigurationCheckResult.valid()",
    )
    return make_source(entry, {"message.txt": "saved"})


async def _submit(database: Database, origin: str, declaration: str) -> UUID:
    source = _source(declaration)
    async with open_sdk_draft_validator(max_processes=1, deadline_seconds=8) as validator:
        if origin == "installed":
            selection = InstalledSelection(1, (InstalledPackage("example", "example.dist-info", ("issues",)),))
            result = await reconcile_installed(database, selection, validator, _PackageReader(source))
            assert result is ReconcileResult.APPLIED
            connector, = await DatabaseManagedConnectorCatalogStore(database).list_connectors()
            return connector.connector_id
        author = AdministratorDraftAuthor(DraftAuthor("issuer", "author"))
        drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
        receipt = await drafts.create(author, source)
        submission = SdkConnectorSubmit(
            drafts, lambda: SdkDraftValidation(drafts, validator, 1), DatabaseManagedConnectorStore(database),
        )
        managed = await submission.submit(author, receipt.draft_id, receipt.revision_id)
        assert isinstance(managed, ManagedConnectorReceipt)
        return managed.connector_id


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> ControlledNetwork:
    network = ControlledNetwork()
    monkeypatch.setattr(anyio, "getaddrinfo", network.resolve)
    monkeypatch.setattr(asyncio, "open_connection", network.connect)
    return network


@pytest.fixture
def admin(settings: APISettings, request: pytest.FixtureRequest, network: ControlledNetwork) -> Iterator[SdkAdminTarget]:
    settings.admin_authentication.mode = "simulation"
    settings.admin_authentication.simulated_admin = True
    origin, declaration = getattr(request, "param", ("mcp", "health"))
    with sdk_admin_client(settings) as (client, runtime):
        assert client.portal is not None
        identifier = client.portal.call(_submit, runtime.database, origin, declaration)
        yield SdkAdminTarget(client, runtime, identifier)


def _save(admin: SdkAdminTarget, binding: dict[str, object], **others: object) -> str:
    client = admin.client
    changes = changes_from_form(client.get(admin.url), issues=binding, **others)
    edit = {"connector_id": str(admin.connector_id), "changes": changes}
    pending = client.post(
        f"{_REVIEWS}/sdk-bindings", headers=_HEADERS, json={"operation": "save_sdk_bindings", **edit},
    ).raise_for_status().json()
    result = client.post(
        f"{_REVIEWS}/{pending['interaction_id']}/sdk-bindings", headers=_HEADERS, json={"decision": "approve", **edit},
    ).raise_for_status().json()
    assert result["status"] == "completed"
    return client.get(admin.url).raise_for_status().json()["revision"]


@pytest.mark.parametrize("admin", [("mcp", "health"), ("installed", "health")], indirect=True)
def test_explicit_saved_probe_sends_once_and_never_mutates_configuration(
    admin: SdkAdminTarget, network: ControlledNetwork, monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision = _save(admin, _BEARER)
    check = AsyncMock()
    monkeypatch.setattr(AdminSdkRuntime, "check_configuration", check)
    before = admin.client.get(admin.url).raise_for_status().json()
    assert before["connection_test"] and not before["published"]
    assert not network.lookups
    for status, expected in [(204, "success"), (302, "failed"), (401, "failed"), (503, "failed")]:
        network.response = f"HTTP/1.1 {status} Private\r\nLocation: https://other.example/\r\n\r\nprivate".encode()
        response = admin.client.post(
            f"{admin.connector_url}/connection-test", headers=_HEADERS, json={"expected_revision": revision},
        )
        assert response.raise_for_status().json() == {"status": expected}
    check.assert_not_awaited()
    assert [attempt.hostname for attempt in network.attempts] == ["api.example.test"] * 4
    for writer in network.writers:
        request, = writer.writes
        assert request.startswith(b"GET /v1/health HTTP/1.1\r\n")
        assert f"Authorization: Bearer {_TOKEN}\r\n".encode() in request
    assert admin.client.get(admin.url).raise_for_status().json() == before


def test_rejects_unsaved_stale_and_forged_probe_commands(
    admin: SdkAdminTarget, network: ControlledNetwork, settings: APISettings,
) -> None:
    path = f"{admin.connector_url}/connection-test"
    client = admin.client
    unsaved = client.get(admin.url).raise_for_status().json()
    assert not unsaved["connection_test"]
    body = {"expected_revision": unsaved["revision"]}
    assert client.post(path, headers=_HEADERS, json=body).json() == {"status": "failed"}
    previous = _save(admin, _BEARER)
    revision = _save(admin, {**_BEARER, "bearer_token": "rotated"})
    assert client.post(path, headers=_HEADERS, json={"expected_revision": previous}).json() == {"status": "failed"}
    body = {"expected_revision": revision}
    for extra in ("endpoint", "operation", "bearer_token", "arguments"):
        response = client.post(path, headers=_HEADERS, json={**body, extra: _TOKEN})
        assert response.status_code == 422 and _TOKEN not in response.text
    assert client.post(path, headers={**_HEADERS, "Origin": "https://foreign.example"}, json=body).status_code == 404
    assert client.post(path + "?operation=health", headers=_HEADERS, json=body).status_code == 422
    settings.admin_authentication.simulated_admin = False
    assert client.post(path, headers=_HEADERS, json=body).status_code in {401, 403, 404}
    assert not network.lookups


@pytest.mark.parametrize("admin", [("mcp", "headers"), ("mcp", "absent")], indirect=True)
def test_unsupported_mapping_or_absent_declaration_sends_nothing(admin: SdkAdminTarget, network: ControlledNetwork) -> None:
    form = admin.client.get(admin.url).raise_for_status().json()
    binding = {
        "authentication_type": "header_token", "origin": "https://api.example.test", "header_tokens": {"secret": _TOKEN},
    } if form["http_authentication"]["targets"][0].get("token_headers") else _BEARER
    revision = _save(admin, binding)
    assert admin.client.get(admin.url).raise_for_status().json()["connection_test"] is False
    response = admin.client.post(
        f"{admin.connector_url}/connection-test", headers=_HEADERS, json={"expected_revision": revision},
    )
    assert response.raise_for_status().json() == {"status": "failed"}
    assert not network.lookups


@pytest.mark.parametrize("admin", [("mcp", "unrelated_headers"), ("installed", "unrelated_headers")], indirect=True)
def test_unrelated_header_target_does_not_disable_probe(admin: SdkAdminTarget, network: ControlledNetwork) -> None:
    revision = _save(admin, _BEARER, archive={
        "authentication_type": "header_token", "origin": "https://archive.example.test", "header_tokens": {"secret": "archive-token"},
    })
    assert admin.client.get(admin.url).raise_for_status().json()["connection_test"] is True
    assert not network.lookups
    response = admin.client.post(
        f"{admin.connector_url}/connection-test", headers=_HEADERS, json={"expected_revision": revision},
    )
    assert response.raise_for_status().json() == {"status": "success"}
    attempt, = network.attempts
    assert attempt.hostname == "api.example.test"


def test_authority_lost_during_connect_prevents_credential_lookup(
    admin: SdkAdminTarget, network: ControlledNetwork, settings: APISettings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision = _save(admin, _BEARER)
    lookup = AsyncMock()
    monkeypatch.setattr(DatabaseSdkHttpAuthenticationStore, "bearer_token_for", lookup)

    async def revoke(host: str, port: int, *, type: int) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        settings.admin_authentication.simulated_admin = False
        return await network.resolve(host, port, type=type)

    monkeypatch.setattr(anyio, "getaddrinfo", revoke)
    response = admin.client.post(
        f"{admin.connector_url}/connection-test", headers=_HEADERS, json={"expected_revision": revision},
    )
    assert response.raise_for_status().json() == {"status": "failed"}
    lookup.assert_not_awaited()
    writer, = network.writers
    assert not writer.writes


@pytest.mark.parametrize("revoked", ["credential", "administrator"])
def test_revocation_after_lookup_prevents_send(
    admin: SdkAdminTarget, network: ControlledNetwork, settings: APISettings, revoked: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision = _save(admin, _BEARER)
    resolve = DatabaseSdkHttpAuthenticationStore.bearer_token_for

    async def revoke(store: DatabaseSdkHttpAuthenticationStore, key: SdkHttpAuthenticationKey, version: UUID) -> SecretStr:
        token = await resolve(store, key, version)
        if revoked == "credential":
            await remove_saved_binding(admin.runtime.database, key, version)
        else:
            settings.admin_authentication.simulated_admin = False
        return token

    monkeypatch.setattr(DatabaseSdkHttpAuthenticationStore, "bearer_token_for", revoke)
    response = admin.client.post(
        f"{admin.connector_url}/connection-test", headers=_HEADERS, json={"expected_revision": revision},
    )
    assert response.raise_for_status().json() == {"status": "failed"}
    writer, = network.writers
    assert not writer.writes
