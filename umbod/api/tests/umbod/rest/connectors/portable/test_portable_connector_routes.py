import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from inspect import getsource
from pathlib import Path
from typing import Never
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from umbod_sdk.connectors.models import ConnectorConfigurationCheckResult
from fastapi.testclient import TestClient
from starlette.routing import Mount

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.capability_operations import activate, invocation_policy
from tests.support.connector_grant_http import patch_connector_grants, register_group
from tests.support.connector_permissions import permission_grants
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from tests.support.messaging import reject_database_event_appends
from tests.support.portable_admin_applications import portable_admin_application, set_portable_authoring
from tests.support.system_settings import save_raw_settings
from tests.umbod.infrastructure.portable_connectors.fixtures import configuration_probe
from umbod.core.activation.factories import create_capability_activation_store
from umbod.core.capabilities.descriptions import ConnectorCapabilityDescriptionKey, SystemCapabilityDescription
from umbod.core.capabilities.descriptions.factories import ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory
from umbod.core.connectors.portable.contracts import PortableHttpTarget, PreparedPortableConnector
from umbod.core.connectors.portable.draft_validation.models import (
    AbsentOutputSchema,
    DeclaredOutputSchema,
    ValidatedManifestSnapshot,
    ValidatedToolSnapshot,
)
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, DraftReceipt, DraftRevision,
)
from umbod.core.connectors.portable.managed import DatabaseManagedConnectorStore, deletion_store
from umbod.core.connectors.portable.managed.administration import ManagedPortableAdministration
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedToolInventory,
    ManagedToolInventoryUnavailable,
)
from umbod.core.connectors.portable.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.portable.managed.configuration_schema import (
    inactive_connector_snapshot,
)
from umbod.core.connectors.portable.managed.http_authentication import PortableHttpAuthenticationKey
from umbod.core.configuration.persistence import AuthenticatedTextCipher
from umbod.core.connectors.portable.managed.http_authentication_store import DatabasePortableHttpAuthenticationStore
from umbod.core.connectors.portable.managed.models import ManagedConnectorReceipt, PortableConnectorSubmission
from umbod.core.connectors.portable.managed.pinned_source import DatabasePinnedPortableSourceReader, PinnedPortableBundle, PinnedPortableHttpTargets, PinnedPortableSourceUnavailable
from umbod.core.connectors.portable.managed.ports import ManagedCatalogUnavailable, ManagedConnectorNotFound
from umbod.core.connectors.portable.managed.readiness import ManagedPortableReadiness
from umbod.core.connectors.portable.managed.readiness_ports import ConfigurationReadinessRecheck, SavedPortableReadiness
from umbod.core.connectors.portable.managed.readiness_store import DatabaseManagedPortableReadinessStore
from umbod.core.connectors.portable.ports import PortableExecutionError, PortableExecutionTimeout
from umbod.core.diagnostics import ApplicationFailure, ApplicationFailureKind
from umbod.core.identity.portable import portable_permission_id
from umbod.core.invocation import ConnectorInvocationPolicyUpdate, compare_and_set_invocation_policies
from umbod.core.invocation.policy import ConnectorInvocationPolicyKey, ConnectorInvocationPolicyRecord
from umbod.core.invocation.policy_store import DatabaseConnectorInvocationPolicyStore
from umbod.core.messaging import DatabaseEventStream
from umbod.core.permissions.domain import ConnectorCapabilityRef, GroupPermissionSet
from umbod.core.permissions.factories import create_group_permission_store
from umbod.core.persistence import Database, DatabaseSession, PersistenceOperationError, PersistenceRuntime, TransactionMode
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.publishing.factories import create_connector_publishing_store
from umbod.core.publishing.stores.service import ConnectorPublishingStoreService
from umbod.core.system_settings.provider_exposure import ExposureStore
from umbod.core.tool_exposure import ProviderExposure
from umbod.core.connectors.portable.managed.factory import ReadyPortablePublication
from umbod.rest.connectors.capabilities import router as capabilities_router
from umbod.rest.connectors.configuration import router as configuration_router
from umbod.rest.connectors.portable import router as portable_router
from umbod.rest.connectors.portable.diagnostics import get_portable_application_failures
from umbod.rest.connectors.publication_routes import router as publication_router
from umbod.rest.dependencies import DEPENDENCY_FACTORIES_STATE_KEY
from umbod.portable_runtime import AdminPortableRuntime
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

_BASE = "/api/admin/connectors/portable"
_INVENTORY = "/api/admin/connectors/inventory"
_PORTABLE_INVENTORY = f"{_INVENTORY}?kind=portable"
_VALID = {"workspace": "demo", "mode": "preview"}
_HTTP_SECRET = "test-portable-configuration-secret"
_HTTP_TOKEN = "private-tracker-token"
_CONFIGURATION_CHECK = (
    'if configuration["mode"] == "preview":\n'
    '        return ConfigurationCheckResult.valid()\n'
    '    return ConfigurationCheckResult.invalid(message="Correct the highlighted setting.", field_messages={\n'
    '        "mode": "Choose an allowed operating mode.",\n'
    '        "workspace": "Use " + configuration["workspace"],\n'
    '        "unknown": "Choose a known field.",\n'
    '    })'
)


def _activation(tool_id: str, status: str) -> dict[str, object]:
    return {"operations": [activate("tool", tool_id, status)]}



def _tool_configuration(tool_id: str, status: str, mode: str, revision: int) -> dict[str, object]:
    return {
        "name": tool_id, "title": tool_id, "activation_status": status, "invocation_mode": mode,
        "policy_revision": revision, "description": "Detect accidental execution of the inactive connector.",
        "input_schema": {"type": "object", "additionalProperties": False}, "output_schema": None,
    }


@dataclass(frozen=True)
class PortableAdminTarget:
    client: TestClient
    runtime: PersistenceRuntime
    connector_id: UUID

    @property
    def connector_url(self) -> str:
        return f"{_BASE}/{self.connector_id}"

    @property
    def url(self) -> str:
        return f"{self.connector_url}/configuration"

    @property
    def tools_url(self) -> str:
        return f"{self.connector_url}/capabilities?include=tools"


@dataclass(frozen=True)
class PortableAdmin(PortableAdminTarget):
    private_revision: DraftReceipt


def _headers(group: str) -> dict[str, str]:
    token = json.dumps(
        {"signature": "trusted", "claims": {"sub": "private-actor", "groups": [group]}}
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> APISettings:
    deployment = tmp_path / "availability.json"
    deployment.write_text('{"connectors":[]}', encoding="utf-8")
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    return APISettings(
        rest={"metrics_enabled": False},
        admin_authentication={
            "mode": "jwt",
            "environment": "development",
            "jwt_header_name": "Authorization",
        },
        endpoints={"site_base_url": "https://site.example.com"},
        connector_security={"configuration_secret": _HTTP_SECRET},
    )


@contextmanager
def _portable_admin_client(
    settings: APISettings, routes: FastApiTestApplicationFactory | None = None,
) -> Iterator[tuple[TestClient, PersistenceRuntime]]:
    if routes is not None:
        with TestClient(portable_admin_application(routes.create(), settings)) as client:
            yield client, client.app_state[DEPENDENCY_FACTORIES_STATE_KEY].persistence_runtime
        return
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, [])
    with TestClient(create_app_with_dependency_factories(factories)) as client:
        yield client, runtime


@pytest.fixture
def unseeded_admin(settings: APISettings) -> Iterator[PortableAdminTarget]:
    with _portable_admin_client(settings) as (client, runtime):
        yield PortableAdminTarget(client, runtime, uuid4())


@pytest.fixture
def portable_admin(settings: APISettings) -> Iterator[PortableAdmin]:
    with _portable_admin(settings) as admin:
        yield admin


@pytest.fixture(scope="module")
def validation_routes(reuse_admin_routes: bool) -> FastApiTestApplicationFactory:
    return FastApiTestApplicationFactory(
        configuration_router, capabilities_router, publication_router, portable_router,
        reuse_routes=reuse_admin_routes,
    )


@pytest.fixture
def validation_admin(settings: APISettings, validation_routes: FastApiTestApplicationFactory) -> Iterator[PortableAdmin]:
    with _portable_admin(settings, routes=validation_routes) as admin:
        yield admin


@contextmanager
def _portable_admin(
    settings: APISettings, operation_name: str = "probe", *, additional_operation: str | None = None,
    unsupported_output_schema: bool = False, http_targets: dict[str, str | PortableHttpTarget] | None = None,
    check_body: str = _CONFIGURATION_CHECK, token_headers: dict[str, str] | None = None,
    routes: FastApiTestApplicationFactory | None = None,
) -> Iterator[PortableAdmin]:
    manifest = configuration_probe.connector.manifest()
    tool = manifest["tools"][0]
    operation_names = (operation_name, additional_operation) if additional_operation else (operation_name,)
    snapshot = inactive_connector_snapshot(
        ValidatedManifestSnapshot(
            manifest_version=manifest["manifest_version"],
            http_targets=http_targets if http_targets is not None else manifest["http_targets"],
            http_operations={
                "find": {
                    "target": "issues", "method": "GET", "path": ["issues"],
                    "headers": {name: {"source": "token", "slot": slot} for slot, name in token_headers.items()},
                },
            } if token_headers else {},
            connector_id=manifest["connector_id"],
            display_name=manifest["display_name"],
            description=manifest["description"],
            capability_description=manifest["capability_description"],
            configuration_schema_json=json.dumps(manifest["configuration_schema"]),
            tools=tuple(
                ValidatedToolSnapshot(
                    operation_name=name, description=tool["description"], input_schema=tool["input_schema"],
                    output_schema=(
                        DeclaredOutputSchema(state="declared", json_schema=tool["output_schema"])
                        if "output_schema" in tool else AbsentOutputSchema(state="absent")
                    ),
                )
                for name in operation_names
            ),
        )
    )
    source = getsource(configuration_probe).replace(
        'raise RuntimeError("Configuration check must not run for the inactive fixture")',
        check_body,
    ).replace('name="probe"', f'name="{operation_name}"')
    if http_targets:
        source = source.replace(
            "http_targets={}", f"http_targets={http_targets!r}",
        )
    if unsupported_output_schema:
        source = source.replace('    name="probe",', '    name="probe",\n    output_schema={"type": "string", "pattern": "^probe$"},')
    if additional_operation:
        declaration = source[source.index("@connector.tool("):]
        source += "\n\n" + declaration.replace(f'name="{operation_name}"', f'name="{additional_operation}"').replace(
            "def probe(", f"def {additional_operation}(",
        )
    revision = DraftReceipt(uuid4(), uuid4(), sha256(source.encode()).hexdigest())
    author = DraftAuthor("test-issuer", "private-author")
    submission = PortableConnectorSubmission(revision, "private-profile", snapshot, submitted_by=author)
    with _portable_admin_client(settings, routes) as (client, runtime):
        assert client.portal is not None
        client.portal.call(
            DatabaseDraftStore(runtime.database).create,
            AdministratorDraftAuthor(author),
            DraftRevision(revision, source),
        )
        receipt = client.portal.call(
            DatabaseManagedConnectorStore(runtime.database).submit, submission
        )
        assert isinstance(receipt, ManagedConnectorReceipt)
        yield PortableAdmin(client, runtime, receipt.connector_id, revision)


@pytest.fixture
def portable_http_admin(settings: APISettings) -> Iterator[PortableAdmin]:
    with _portable_admin(settings, http_targets={"issues": "Find issues"}) as admin:
        yield admin


def _authentication_body(revision_id: UUID, **overrides: str) -> dict[str, str]:
    return {
        "expected_active_revision_id": str(revision_id),
        "origin": "HTTPS://Tracker.Example/",
        "authentication_type": "bearer",
        "bearer_token": _HTTP_TOKEN,
        **overrides,
    }


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", _PORTABLE_INVENTORY),
        ("GET", _BASE + "/{connector_id}/runtime"),
        ("GET", _BASE + "/{connector_id}/http-authentication"),
        ("DELETE", _BASE + "/{connector_id}"),
    ],
)
def test_portable_catalog_readiness_failure_returns_sanitized_uncacheable_unavailability(
    unseeded_admin: PortableAdminTarget, monkeypatch: pytest.MonkeyPatch, method: str, path: str,
) -> None:
    async def unavailable() -> None:
        raise PersistenceStartupError("private persistence startup diagnostics")

    monkeypatch.setattr(unseeded_admin.runtime.readiness, "ensure_ready", unavailable)
    response = unseeded_admin.client.request(
        method, path.format(connector_id=unseeded_admin.connector_id), headers=_headers("umbod-admins"),
    )

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "portable_connector_catalog_unavailable"}}


def test_catalog_does_not_translate_unexpected_readiness_failure_to_unavailability(
    unseeded_admin: PortableAdminTarget, monkeypatch: pytest.MonkeyPatch,
) -> None:
    failure = RuntimeError("unexpected readiness defect")

    async def fail() -> None:
        raise failure

    monkeypatch.setattr(unseeded_admin.runtime.readiness, "ensure_ready", fail)
    with pytest.raises(RuntimeError) as raised:
        unseeded_admin.client.get(_PORTABLE_INVENTORY, headers=_headers("umbod-admins"))

    assert raised.value is failure


def test_runtime_dependency_distinguishes_missing_runtime_from_unauthorized_caller(unseeded_admin: PortableAdminTarget) -> None:
    client = unseeded_admin.client
    del client.app_state["admin_portable_runtime"]
    url = f"{unseeded_admin.connector_url}/runtime"

    denied = client.get(url, headers=_headers("members"))
    unavailable = client.get(url, headers=_headers("umbod-admins"))

    assert denied.status_code == 403
    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": {"code": "portable_runtime_unavailable"}}
    assert unavailable.headers["Cache-Control"] == "no-store"


def test_runtime_dependency_does_not_translate_unexpected_composition_failure(
    unseeded_admin: PortableAdminTarget, monkeypatch: pytest.MonkeyPatch,
) -> None:
    failure = RuntimeError("unexpected publishing store construction defect")

    async def fail(_database: Database) -> ConnectorPublishingStoreService:
        raise failure

    monkeypatch.setattr("umbod.core.connectors.portable.managed.factory.create_connector_publishing_store", fail)
    with pytest.raises(RuntimeError) as raised:
        unseeded_admin.client.get(f"{unseeded_admin.connector_url}/runtime", headers=_headers("umbod-admins"))

    assert raised.value is failure


def test_http_authentication_roundtrip_exposes_only_canonical_metadata(portable_http_admin: PortableAdmin) -> None:
    admin = portable_http_admin
    url = f"{admin.connector_url}/http-authentication"
    headers = _headers("umbod-admins")
    target = {"target_id": "issues", "description": "Find issues", "token_headers": {}, "authentication_requirement": "unspecified", "scopes": []}
    metadata = {"origin": "https://tracker.example", "authentication_type": "bearer"}
    expected = {"active_revision_id": str(admin.private_revision.revision_id)}

    initial = admin.client.get(url, headers=headers)
    saved = admin.client.put(f"{url}/issues", json=_authentication_body(admin.private_revision.revision_id), headers=headers)
    bearer = admin.client.get(url, headers=headers)
    none_body = _authentication_body(admin.private_revision.revision_id, authentication_type="none")
    del none_body["bearer_token"]
    updated = admin.client.put(f"{url}/issues", json=none_body, headers=headers)
    unauthenticated = admin.client.get(url, headers=headers)
    deleted = admin.client.delete(
        f"{url}/issues", params={"expected_active_revision_id": str(admin.private_revision.revision_id)}, headers=headers,
    )

    assert saved.status_code == updated.status_code == deleted.status_code == 204
    assert saved.content == updated.content == deleted.content == b""
    assert initial.status_code == bearer.status_code == unauthenticated.status_code == 200
    assert initial.json() == {**expected, "targets": [{**target, "authentication": None}]}
    assert bearer.json() == {**expected, "targets": [{**target, "authentication": metadata}]}
    assert unauthenticated.json() == {
        **expected, "targets": [{**target, "authentication": {**metadata, "authentication_type": "none"}}],
    }
    assert admin.client.get(url, headers=headers).json() == initial.json()
    assert all(r.headers["Cache-Control"] == "no-store" for r in (initial, saved, bearer, updated, unauthenticated, deleted))


@pytest.mark.parametrize(
    ("target_id", "changes", "status_code", "code"),
    [
        ("issues", {"authentication_type": "none"}, 422, "invalid_portable_request"),
        ("issues", {"authentication_type": "invalid"}, 422, "invalid_portable_request"),
        ("issues", {"bearer_token": _HTTP_TOKEN + "\r\n"}, 422, "invalid_portable_request"),
        ("issues", {"bearer_token": ""}, 422, "invalid_portable_request"),
        ("issues", {"expected_active_revision_id": "not-a-uuid"}, 422, "invalid_portable_request"),
        ("issues", {"origin": "https://secret-user@tracker.example"}, 422, "invalid_portable_request"),
        ("issues", {"origin": "https://127.0.0.1"}, 422, "invalid_portable_request"),
        ("issues", {"expected_active_revision_id": str(uuid4())}, 409, "portable_http_authentication_revision_stale"),
        ("not_declared", {}, 404, "portable_http_target_undeclared"),
    ],
)
def test_http_authentication_rejects_bad_requests_without_echoing_bearer_token(
    portable_http_admin: PortableAdmin, target_id: str, changes: dict[str, str], status_code: int, code: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin = portable_http_admin
    url = f"{admin.connector_url}/http-authentication"
    headers = _headers("umbod-admins")
    response = admin.client.put(
        f"{url}/{target_id}", json=_authentication_body(admin.private_revision.revision_id, **changes), headers=headers,
    )

    assert response.status_code == status_code
    assert response.json() == {"detail": {"code": code}}
    assert response.headers["Cache-Control"] == "no-store"
    assert _HTTP_TOKEN not in response.text
    assert _HTTP_TOKEN not in caplog.text
    assert admin.client.get(url, headers=headers).json()["targets"][0]["authentication"] is None


def test_oauth2_target_requires_approved_scopes_and_never_returns_client_credentials(
    settings: APISettings, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    target: PortableHttpTarget = {"description": "Find issues", "authentication": "oauth2", "scopes": ["issues:read"]}
    with _portable_admin(settings, http_targets={"issues": target}) as admin:
        url = f"{admin.connector_url}/http-authentication"
        headers = _headers("umbod-admins")
        metadata = {
            "origin": "https://tracker.example", "authentication_type": "oauth2",
            "token_endpoint": "https://auth.example/token", "scopes": ["issues:read", "users:read"],
        }
        body = {
            **metadata, "expected_active_revision_id": str(admin.private_revision.revision_id),
            "client_id": "private-client", "client_secret": _HTTP_TOKEN,
        }
        for invalid in (
            {**body, "scopes": ["users:read"]}, {**body, "client_secret": _HTTP_TOKEN + " "},
            {**body, "token_endpoint": f"https://auth.example/token?secret={_HTTP_TOKEN}"},
            _authentication_body(admin.private_revision.revision_id),
        ):
            rejected = admin.client.put(f"{url}/issues", json=invalid, headers=headers)
            assert rejected.status_code == 422
            assert _HTTP_TOKEN not in rejected.text and "private-client" not in rejected.text

        saved = admin.client.put(f"{url}/issues", json=body, headers=headers)
        assert saved.status_code == 204
        assert admin.client.get(url, headers=headers).json()["targets"] == [{
            "target_id": "issues", "description": "Find issues", "token_headers": {},
            "authentication_requirement": "oauth2", "scopes": ["issues:read"], "authentication": metadata,
        }]
        assert _HTTP_TOKEN not in caplog.text and "private-client" not in caplog.text

        def unavailable(cipher: AuthenticatedTextCipher, ciphertext: str) -> Never:
            raise ValueError("Invalid encrypted binding")

        monkeypatch.setattr(AuthenticatedTextCipher, "decrypt", unavailable)
        binding, = admin.client.get(url, headers=headers).json()["targets"]
        assert binding["credentials_unavailable"] and binding["authentication"] is None
        removed = admin.client.delete(
            f"{url}/issues", params={"expected_active_revision_id": str(admin.private_revision.revision_id)}, headers=headers,
        )
        assert removed.status_code == 204
        assert "credentials_unavailable" not in admin.client.get(url, headers=headers).json()["targets"][0]


def test_header_target_accepts_only_header_tokens_and_exposes_only_metadata(settings: APISettings) -> None:
    mapping = {"key": "X-API-Key", "account": "X-Account"}
    with _portable_admin(settings, http_targets={"issues": "Find issues"}, token_headers=mapping) as admin:
        url = f"{admin.connector_url}/http-authentication"
        headers = _headers("umbod-admins")
        bearer = _authentication_body(admin.private_revision.revision_id)
        metadata = {"origin": "https://tracker.example", "authentication_type": "header_token"}
        body = {**metadata, "expected_active_revision_id": str(admin.private_revision.revision_id)}
        tokens = {"key": _HTTP_TOKEN, "account": "private-account"}
        saved = admin.client.put(f"{url}/issues", json={**body, "header_tokens": tokens}, headers=headers)
        assert saved.status_code == 204
        for invalid in (
            bearer, {**body, "authentication_type": "none"}, body, {**body, "header_token": _HTTP_TOKEN},
            {**body, "header_tokens": {**tokens, "key": _HTTP_TOKEN + " "}}, {**body, "header_tokens": {"key": _HTTP_TOKEN}},
            {**body, "header_tokens": {**tokens, "extra": _HTTP_TOKEN}},
        ):
            response = admin.client.put(f"{url}/issues", json=invalid, headers=headers)
            assert response.status_code == 422
            assert _HTTP_TOKEN not in response.text
        assert admin.client.get(url, headers=headers).json()["targets"] == [{
            "target_id": "issues", "description": "Find issues", "token_headers": mapping, "authentication": metadata,
            "authentication_requirement": "unspecified", "scopes": [],
        }]


def test_ordinary_target_rejects_header_token(portable_http_admin: PortableAdmin) -> None:
    admin = portable_http_admin
    body = _authentication_body(admin.private_revision.revision_id, authentication_type="header_token")
    body["header_tokens"] = {"default": body.pop("bearer_token")}
    response = admin.client.put(f"{admin.connector_url}/http-authentication/issues", json=body, headers=_headers("umbod-admins"))
    assert response.status_code == 422
    assert _HTTP_TOKEN not in response.text


def test_bearer_update_requires_replacement_token_and_keeps_saved_configuration(portable_http_admin: PortableAdmin) -> None:
    admin = portable_http_admin
    url = f"{admin.connector_url}/http-authentication/issues"
    headers = _headers("umbod-admins")
    body = _authentication_body(admin.private_revision.revision_id)
    assert admin.client.put(url, json=body, headers=headers).status_code == 204
    del body["bearer_token"]

    response = admin.client.put(url, json={**body, "origin": "https://other.example"}, headers=headers)

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_portable_request"}}
    listed = admin.client.get(f"{admin.connector_url}/http-authentication", headers=headers)
    assert listed.json()["targets"][0]["authentication"] == {
        "authentication_type": "bearer", "origin": "https://tracker.example",
    }


def test_http_authentication_routes_require_verified_administrator(unseeded_admin: PortableAdminTarget) -> None:
    admin = unseeded_admin
    url = f"{admin.connector_url}/http-authentication"
    user = _headers("umbod-users")
    revision_id = uuid4()
    assert admin.client.get(url, headers=user).status_code == 403
    assert admin.client.put(f"{url}/issues", json=_authentication_body(revision_id), headers=user).status_code == 403
    assert admin.client.delete(
        f"{url}/issues", params={"expected_active_revision_id": str(revision_id)}, headers=user,
    ).status_code == 403


def test_http_authentication_block_publication_but_not_offline_configuration_check(
    portable_http_admin: PortableAdmin,
) -> None:
    admin = portable_http_admin
    headers = _headers("umbod-admins")

    checked = admin.client.post(f"{admin.url}/validations", headers=headers, json={"configuration": _VALID})
    publish = admin.client.post(f"{admin.connector_url}/publish", headers=headers)

    assert checked.status_code == 200
    assert checked.json()["valid"] is True
    assert publish.status_code == 409
    assert publish.json()["detail"]["reason"] == "missing_http_authentication"


def test_publication_guard_rejects_authentication_revoked_between_preparation_and_write(
    portable_http_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = portable_http_admin
    headers = _headers("umbod-admins")
    authentication_url = f"{admin.connector_url}/http-authentication/issues"
    assert admin.client.put(
        authentication_url, json=_authentication_body(admin.private_revision.revision_id), headers=headers,
    ).status_code == 204
    assert admin.client.put(admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    recheck = ManagedPortableReadiness.recheck
    store = DatabasePortableHttpAuthenticationStore(admin.runtime.database, AuthenticatedTextCipher(_HTTP_SECRET), bearer_encryption_available=True)

    async def recheck_then_revoke(
        readiness: ManagedPortableReadiness, connector_id: UUID,
    ) -> ConfigurationReadinessRecheck:
        result = await recheck(readiness, connector_id)
        if result == "ready":
            await store.delete(PortableHttpAuthenticationKey(connector_id, admin.private_revision.revision_id, "issues"))
        return result

    monkeypatch.setattr(ManagedPortableReadiness, "recheck", recheck_then_revoke)

    response = admin.client.post(f"{admin.connector_url}/publish", headers=headers)

    assert response.status_code == 409
    assert admin.client.get(f"{admin.connector_url}/runtime", headers=headers).json()["published"] is False


def test_inventory_combines_exactly_the_three_scoped_sections(portable_admin: PortableAdmin) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    combined = client.get(_INVENTORY, headers=headers)

    assert combined.status_code == 200
    sections = combined.json()["items"]
    assert sorted(section["kind"] for section in sections) == ["downstream_mcp", "native", "portable"]
    for section in sections:
        kind = section["kind"]
        scoped = client.get(_INVENTORY, params={"kind": kind}, headers=headers)
        assert scoped.status_code == 200
        assert scoped.json() == {"items": [section]}
        assert set(section) == {"kind", "status", "connectors"}
        assert section["status"] == "available"
        assert isinstance(section["connectors"], list)
    portable = next(section for section in sections if section["kind"] == "portable")
    assert portable["connectors"][0]["id"] == str(portable_admin.connector_id)


@pytest.mark.parametrize("query", ["kind=unknown", "kind=native&kind=portable", "kind=native&kind=native"])
def test_inventory_rejects_unknown_or_repeated_filter(portable_admin: PortableAdmin, query: str) -> None:
    response = portable_admin.client.get(f"{_INVENTORY}?{query}", headers=_headers("umbod-admins"))
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "invalid_inventory_request"}}


def test_portable_catalog_failure_is_isolated_only_in_combined_inventory(
    unseeded_admin: PortableAdminTarget, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unavailable(_store: DatabaseManagedConnectorCatalogStore) -> Never:
        raise ManagedCatalogUnavailable("private catalog diagnostics")

    monkeypatch.setattr(DatabaseManagedConnectorCatalogStore, "list_connectors", unavailable)
    client = unseeded_admin.client
    headers = _headers("umbod-admins")
    scoped = client.get(_PORTABLE_INVENTORY, headers=headers)
    combined = client.get(_INVENTORY, headers=headers)

    assert scoped.status_code == 503
    assert scoped.json() == {"detail": {"code": "portable_connector_catalog_unavailable"}}
    assert combined.status_code == 200
    assert combined.json() == {"items": [
        {"kind": "native", "status": "available", "connectors": []},
        {"kind": "downstream_mcp", "status": "available", "connectors": []},
        {"kind": "portable", "status": "unavailable"},
    ]}


def _inventory_summary(detail: dict[str, object]) -> dict[str, object]:
    return {
        "id": detail["connector_id"], "display_name": detail["name"], "description": detail["description"],
        "status": detail["status"], "configured": detail["configured"],
    }


def test_portable_inventory_detail_matches_summary_by_raw_id(portable_admin: PortableAdmin) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    listed = client.get(_PORTABLE_INVENTORY, headers=headers)
    detail = client.get(f"{_INVENTORY}/portable/{portable_admin.connector_id}", headers=headers)

    assert detail.status_code == listed.status_code == 200
    assert _inventory_summary(detail.json()) == listed.json()["items"][0]["connectors"][0]


def test_portable_inventory_detail_rejects_unknown_and_private_ids(portable_admin: PortableAdmin) -> None:
    for raw_id in (uuid4(), portable_admin.private_revision.revision_id, "not-a-uuid"):
        response = portable_admin.client.get(f"{_INVENTORY}/portable/{raw_id}", headers=_headers("umbod-admins"))
        assert response.status_code == 404


@pytest.mark.parametrize(("method", "suffix"), [("GET", ""), ("PUT", ""), ("POST", "/validations")])
def test_portable_configuration_rejects_noncanonical_connector_ids_without_writes(
    portable_admin: PortableAdmin, method: str, suffix: str,
) -> None:
    headers = _headers("umbod-admins")
    client = portable_admin.client
    connector_id = portable_admin.connector_id
    for alias in (connector_id.hex, f"portable:{connector_id}"):
        response = client.request(
            method, f"{_BASE}/{alias}/configuration{suffix}", headers=headers,
            json={"configuration": _VALID} if method != "GET" else None,
        )
        assert response.status_code == 404
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {"detail": {"code": "portable_connector_not_found"}}

    assert client.get(portable_admin.url, headers=headers).json()["configured"] is False


def test_existing_submission_exposes_only_admin_summary_and_pinned_fields(
    portable_admin: PortableAdmin,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    listed = client.get(_PORTABLE_INVENTORY, headers=headers)
    configuration = client.get(portable_admin.url, headers=headers)
    summary = {
        "connector_id": str(portable_admin.connector_id),
        "name": "Configuration probe",
        "description": "Verifies inactive portable connector configuration.",
        "status": "inactive",
        "configured": False,
    }
    assert listed.status_code == configuration.status_code == 200
    assert (
        listed.headers["Cache-Control"]
        == configuration.headers["Cache-Control"]
        == "no-store"
    )
    assert listed.json() == {
        "items": [{"kind": "portable", "status": "available", "connectors": [_inventory_summary(summary)]}]
    }
    detail = configuration.json()
    assert detail["resource"] == {"kind": "portable", "id": summary["connector_id"]}
    assert detail["display_name"] == summary["name"]
    assert detail["description"] == summary["description"]
    assert detail["values"] == {}
    assert not detail["configured"]
    assert detail["configured_secrets"] == []
    assert detail["available_actions"] == ["validate", "save"]
    schema = detail["schema"]
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert sorted(schema["required"]) == ["mode", "workspace"]
    common = {"type": "string", "writeOnly": False, "maxLength": 1024, "description": "Single-line text without CR or LF."}
    assert schema["properties"] == {
        "mode": {**common, "title": "Mode", "minLength": 0, "enum": ["preview", "review"]},
        "workspace": {**common, "title": "Workspace", "minLength": 1},
    }


def test_inactive_connector_tools_show_only_pinned_declarations(portable_admin: PortableAdmin) -> None:
    response = portable_admin.client.get(portable_admin.tools_url, headers=_headers("umbod-admins"))

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "connector_kind": "portable", "connector_id": str(portable_admin.connector_id),
        "tools_status": "available", "discovered_at": None,
        "tools": [{
            "name": "probe", "title": "probe", "output_schema": None,
            "activation_status": "disabled", "invocation_mode": "direct", "policy_revision": 0,
            "description": "Detect accidental execution of the inactive connector.",
            "input_schema": {"type": "object", "additionalProperties": False},
        }],
    }


@pytest.mark.parametrize("enabled", [False, "invalid-flag-value"])
def test_off_or_unreadable_creation_gate_does_not_prevent_admin_configuration(
    portable_admin: PortableAdmin,
    enabled: bool | str,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    if isinstance(enabled, bool):
        set_portable_authoring(client, enabled, headers)
    else:
        assert client.portal is not None
        client.portal.call(
            save_raw_settings,
            portable_admin.runtime.database,
            {"portable_connectors_enabled": enabled},
        )

    updated = client.put(
        portable_admin.url, json={"configuration": _VALID}, headers=headers
    )

    assert updated.status_code == 200
    assert updated.json()["values"] == _VALID
    assert updated.json()["configured"] is True
    assert client.get(portable_admin.url, headers=headers).json() == updated.json()
    listed = client.get(_PORTABLE_INVENTORY, headers=headers).json()["items"][0]["connectors"]
    assert len(listed) == 1
    assert listed[0]["id"] == updated.json()["resource"]["id"]
    assert listed[0]["configured"] is True


def test_portable_revision_guards_saves_and_validation(validation_admin: PortableAdmin) -> None:
    client, url = validation_admin.client, validation_admin.url
    headers = _headers("umbod-admins")
    original = client.get(url, headers=headers).json()
    body = {"configuration": _VALID, "expected_revision": original["revision"]}
    saved = client.put(url, headers=headers, json=body).raise_for_status().json()
    assert saved["revision"] != original["revision"]
    same = {**body, "expected_revision": saved["revision"]}
    rewritten = client.put(url, headers=headers, json=same).raise_for_status().json()
    assert rewritten["revision"] != saved["revision"]
    stale = {**same, "configuration": {**_VALID, "workspace": "stale"}}
    assert client.put(url, headers=headers, json=stale).status_code == 409
    assert client.post(f"{url}/validations", headers=headers, json=stale).status_code == 409
    assert client.get(url, headers=headers).json() == rewritten


def _forbid_configuration_recheck(monkeypatch: pytest.MonkeyPatch) -> None:
    async def unexpected_recheck(_administration: ManagedPortableAdministration, _id: UUID) -> Never:
        pytest.fail("Readiness recheck ran without a confirmed save")

    monkeypatch.setattr(ManagedPortableAdministration, "recheck_published_configuration", unexpected_recheck)


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (
            '{"configuration":{"mode":"preview"}}',
            {"code": "required_field", "field": "workspace"},
        ),
        (
            '{"configuration":{"workspace":"","mode":"preview"}}',
            {"code": "invalid_length", "field": "workspace"},
        ),
        (
            '{"configuration":{"workspace":"demo","mode":"private-rejected-value"}}',
            {"code": "invalid_choice", "field": "mode"},
        ),
        (
            '{"configuration":{"workspace":"demo","mode":12}}',
            {"code": "invalid_configuration_request"},
        ),
        (
            '{"configuration":{"workspace":"demo","mode":"review","private-unknown-field":"private-rejected-value"}}',
            {"code": "unknown_field"},
        ),
        (
            '{"configuration":{"workspace":"demo","mode":"preview","mode":"review"}}',
            {"code": "invalid_configuration_request"},
        ),
        (
            '{"configuration":{"workspace":"demo","mode":"preview"},"extra":"private"}',
            {"code": "invalid_configuration_request"},
        ),
        ('{"configuration":null}', {"code": "invalid_configuration_request"}),
        (
            '{"configuration":{"workspace":"first\\nsecond","mode":"preview"}}',
            {"code": "invalid_value", "field": "workspace"},
        ),
        (
            '{"configuration":{"mode":"review","workspace":"' + "x" * 1025 + '"}}',
            {"code": "invalid_length", "field": "workspace"},
        ),
        (
            '{"configuration":{"workspace":"\\ud800","mode":"preview"}}',
            {"code": "invalid_value", "field": "workspace"},
        ),
        (" " * 220_000, {"code": "configuration_too_large"}),
    ],
)
def test_invalid_configuration_uses_safe_guidance_and_preserves_configuration(
    portable_admin: PortableAdmin,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    error: dict[str, str],
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    saved = client.put(
        portable_admin.url, json={"configuration": _VALID}, headers=headers
    )
    assert saved.status_code == 200
    _forbid_configuration_recheck(monkeypatch)

    for method, url in (("PUT", portable_admin.url), ("POST", f"{portable_admin.url}/validations")):
        denied = client.request(
            method,
            url,
            content=body,
            headers={**headers, "Content-Type": "application/json"},
        )
        assert denied.status_code == 422
        assert denied.json() == {"detail": error}
        assert denied.headers["Cache-Control"] == "no-store"
        assert client.get(portable_admin.url, headers=headers).json() == saved.json()


def test_unconfirmed_write_returns_safe_reload_guidance_and_no_success(
    portable_admin: PortableAdmin,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    saved = client.put(
        portable_admin.url, json={"configuration": _VALID}, headers=headers
    )
    assert saved.status_code == 200
    _forbid_configuration_recheck(monkeypatch)
    database = portable_admin.runtime.database
    original_session = database.session

    @asynccontextmanager
    async def failed_commit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with original_session(mode=mode) as session:
            yield session
            raise PersistenceOperationError("private storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(database, "session", failed_commit)
        result = client.put(
            portable_admin.url,
            json={"configuration": {"workspace": "replacement", "mode": "review"}},
            headers=headers,
        )

    assert result.status_code == 503
    assert result.json() == {
        "detail": {
            "code": "configuration_write_unconfirmed",
            "message": "Reload the configuration before retrying.",
        }
    }
    assert client.get(portable_admin.url, headers=headers).json() == saved.json()


def test_http_authentication_listing_returns_the_pinned_revision_without_targets_for_version_one(
    portable_admin: PortableAdmin,
) -> None:
    response = portable_admin.client.get(
        f"{portable_admin.connector_url}/http-authentication", headers=_headers("umbod-admins"),
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"active_revision_id": str(portable_admin.private_revision.revision_id), "targets": []}


@pytest.mark.parametrize(("group", "status"), [("umbod-users", 403), ("", 401)])
def test_non_admin_is_denied_at_every_route(
    portable_admin: PortableAdmin, group: str, status: int
) -> None:
    client = portable_admin.client
    headers = _headers(group) if group else {}

    assert client.get(_PORTABLE_INVENTORY, headers=headers).status_code == status
    assert client.delete(portable_admin.connector_url, headers=headers).status_code == status
    assert client.get(portable_admin.url, headers=headers).status_code == status
    assert client.get(portable_admin.tools_url, headers=headers).status_code == status
    assert client.get(f"{portable_admin.connector_url}/runtime", headers=headers).status_code == status
    assert client.get(f"{portable_admin.connector_url}/http-authentication", headers=headers).status_code == status

    assert client.post(f"{portable_admin.connector_url}/unpublish", headers=headers).status_code == status
    assert client.post(
        f"{portable_admin.connector_url}/publish", headers=headers,
    ).status_code == status
    assert client.patch(
        portable_admin.tools_url, headers=headers, json=_activation("probe", "enabled"),
    ).status_code == status
    assert (
        client.put(
            portable_admin.url, json={"configuration": _VALID}, headers=headers
        ).status_code
        == status
    )
    assert (
        client.get(portable_admin.url, headers=_headers("umbod-admins")).json()[
            "configured"
        ]
        is False
    )


def test_disabled_admin_middleware_never_opens_catalog_or_configuration(
    settings: APISettings,
) -> None:
    settings.admin_authentication.mode = "disabled"
    with _portable_admin_client(settings) as (client, runtime):
        admin = PortableAdminTarget(client, runtime, uuid4())
        headers = _headers("umbod-admins")
        assert admin.client.get(_PORTABLE_INVENTORY, headers=headers).status_code == 401
        assert client.get(f"{_INVENTORY}/portable/{admin.connector_id}", headers=headers).status_code == 401
        combined = client.get(_INVENTORY, headers=headers)
        assert combined.status_code == 200
        assert combined.json() == {"items": [
            {"kind": "native", "status": "available", "connectors": []},
            {"kind": "downstream_mcp", "status": "available", "connectors": []},
            {"kind": "portable", "status": "unavailable"},
        ]}
        assert admin.client.get(admin.url, headers=headers).status_code == 401
        assert admin.client.get(admin.tools_url, headers=headers).status_code == 401
        assert (
            admin.client.put(
                admin.url, json={"configuration": _VALID}, headers=headers
            ).status_code
            == 401
        )


@pytest.mark.parametrize(
    ("method", "subpage", "body"),
    [
        ("GET", "configuration", {}),
        ("PUT", "configuration", {"configuration": _VALID}),
        ("POST", "configuration/validations", {"configuration": _VALID}),
        ("GET", "runtime", {}),
        ("POST", "publish", None),
        ("POST", "unpublish", None),
        ("PATCH", "capabilities", _activation("probe", "enabled")),
        ("GET", "capabilities", None),
    ],
)
def test_unknown_or_private_revision_identity_returns_safe_not_found(
    validation_admin: PortableAdmin, method: str, subpage: str, body: dict[str, object] | None,
) -> None:
    for unknown in (
        uuid4(),
        validation_admin.private_revision.revision_id,
        validation_admin.private_revision.draft_id,
        "not-a-uuid",
    ):
        response = validation_admin.client.request(
            method,
            f"{_BASE}/{unknown}/{subpage}",
            json=body,
            headers=_headers("umbod-admins"),
        )
        assert response.status_code == 404
        if subpage == "capabilities" and unknown == "not-a-uuid":
            assert response.json() == {"detail": "Connector not found"}
        else:
            assert response.json() == {"detail": {"code": "portable_connector_not_found"}}


def test_runtime_defaults_are_unpublished_and_disabled_but_enable_can_be_staged(
    portable_admin: PortableAdmin,
) -> None:
    headers = _headers("umbod-admins")
    runtime = portable_admin.client.get(f"{portable_admin.connector_url}/runtime", headers=headers)

    assert runtime.status_code == 200
    assert runtime.headers["Cache-Control"] == "no-store"
    assert runtime.json() == {
        "supported": True,
        "published": False,
        "ready": False,
        "can_publish": False,
        "diagnostic": "not_configured",
        "tools": [{"operation_name": "probe", "enabled": False, "can_enable": True, "invocation_mode": "direct", "policy_revision": 0}],
    }
    staged = portable_admin.client.patch(
        portable_admin.tools_url, json=_activation("probe", "enabled"), headers=headers,
    )
    assert staged.status_code == 200
    expected = {
        "connector_kind": "portable", "connector_id": str(portable_admin.connector_id),
        "tools_status": "available", "discovered_at": None,
        "tools": [_tool_configuration("probe", "enabled", "direct", 0)],
    }
    assert staged.json() == expected
    assert portable_admin.client.get(portable_admin.tools_url, headers=headers).json() == expected
    runtime = portable_admin.client.get(f"{portable_admin.connector_url}/runtime", headers=headers).json()
    assert runtime["published"] is False
    assert runtime["tools"][0]["enabled"] is True


@pytest.mark.parametrize("kind", ["prompt", "resource", "resource_template"])
def test_portable_unsupported_changes_do_not_apply_other_operations(validation_admin: PortableAdmin, kind: str) -> None:
    url = f"{validation_admin.connector_url}/capabilities"
    headers = _headers("umbod-admins")
    before = validation_admin.client.get(url, headers=headers)
    assert before.status_code == 200
    assert set(before.json()) == {"connector_kind", "connector_id", "tools", "tools_status", "discovered_at", "description"}
    response = validation_admin.client.patch(url, headers=headers, json={"operations": [
        activate("tool", "probe", "enabled"),
        {"operation": "set_capability_description", "description": "Uncommitted", "expected_revision": 0},
        activate(kind, "probe", "enabled"),
    ]})
    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "unsupported_capability"}}
    assert validation_admin.client.get(url, headers=headers).json() == before.json()


def test_batch_activation_returns_both_durable_changes(settings: APISettings) -> None:
    with _portable_admin(settings, additional_operation="secondary") as portable_admin:
        headers = _headers("umbod-admins")
        activation = portable_admin.tools_url
        changes = {"operations": [
            activate("tool", "probe", "enabled"),
            activate("tool", "secondary", "enabled"),
        ]}
        saved = portable_admin.client.patch(activation, headers=headers, json=changes)
        assert saved.status_code == 200
        expected = [_tool_configuration(name, "enabled", "direct", 0) for name in ("probe", "secondary")]
        assert saved.json()["tools"] == expected
        observed = portable_admin.client.get(activation, headers=headers)
        assert sorted(observed.json()["tools"], key=lambda item: item["name"]) == expected


def test_policy_can_be_staged_independently_and_conflict_rolls_back_activation(settings: APISettings) -> None:
    with _portable_admin(settings, additional_operation="secondary") as admin:
        client = admin.client
        headers = _headers("umbod-admins")
        url = admin.tools_url
        ask = invocation_policy("probe", "ask", 0)
        changed = client.patch(url, json={"operations": [ask]}, headers=headers)
        assert changed.status_code == 200
        assert changed.json()["tools"] == [_tool_configuration("probe", "disabled", "ask", 1), _tool_configuration("secondary", "disabled", "direct", 0)]
        runtime = client.get(f"{admin.connector_url}/runtime", headers=headers).json()
        assert not runtime["published"] and runtime["diagnostic"] == "not_configured"
        assert next(tool for tool in runtime["tools"] if tool["operation_name"] == "probe")["invocation_mode"] == "ask"

        stale = client.patch(url, json={"operations": [
            activate("tool", "secondary", "enabled"),
            {**ask, "mode": "direct"},
        ]}, headers=headers)
        assert stale.status_code == 409
        assert stale.json() == {"code": "invocation_policy_revision_conflict", "conflicts": [{
            "tool_id": "probe", "expected_revision": 0, "current_mode": "ask", "current_revision": 1,
        }]}
        current = client.get(url, headers=headers).json()["tools"]
        assert sorted(current, key=lambda tool: tool["name"]) == [
            _tool_configuration("probe", "disabled", "ask", 1),
            _tool_configuration("secondary", "disabled", "direct", 0),
        ]

        confirmed = client.patch(url, json={"operations": [
            invocation_policy("probe", "ask", 1), activate("tool", "probe", "enabled"),
        ]}, headers=headers)
        assert confirmed.status_code == 200
        assert confirmed.json()["tools"] == [_tool_configuration("probe", "enabled", "ask", 1), _tool_configuration("secondary", "disabled", "direct", 0)]


@pytest.mark.parametrize("exposure", [
    ProviderExposure(mode="direct"), ProviderExposure(mode="deferred"), ProviderExposure(mode="code_mode"),
])
def test_publication_requires_saved_configuration_and_preserves_disabled_default(
    portable_admin: PortableAdmin, exposure: ProviderExposure,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    configured = client.patch(f"{portable_admin.connector_url}/capabilities?include=exposure", headers=headers, json={
        "operations": [{"operation": "set_tool_exposure", "expected_revision": 0, "policy": exposure.model_dump()}],
    })
    assert configured.status_code == 200
    publication = f"{portable_admin.connector_url}/publish"
    rejected = client.post(publication, headers=headers)
    assert rejected.status_code == 409
    assert rejected.headers["Cache-Control"] == "no-store"
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200

    published = client.post(publication, headers=headers)

    assert published.status_code == 200
    assert published.headers["Cache-Control"] == "no-store"
    assert published.json() == {"connector_id": str(portable_admin.connector_id), "publication_status": "published"}
    runtime = client.get(f"{portable_admin.connector_url}/runtime", headers=headers).json()
    assert runtime["published"] is True
    assert runtime["ready"] is True
    assert runtime["tools"][0]["enabled"] is False


def test_group_batch_grants_and_updates_the_exact_portable_exposure(portable_admin: PortableAdmin) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    permission_id = portable_permission_id(portable_admin.connector_id)
    register_group(client, "readers", headers=headers)
    patch_connector_grants(client, "readers", {
        "connectors": [{"connector_id": permission_id, "permission_status": "enabled"}],
        "exposures": [{"connector_id": permission_id, "expected_revision": 0, "mode": "deferred"}],
    }, headers=headers)

    response = client.get("/api/admin/permissions/assignable-targets?include=exposure", headers=headers)
    assert response.status_code == 200, response.text
    target, = response.json()["connectors"]
    assert target["connector_id"] == permission_id
    assert target["direct_only"] is False
    expected = {"revision": 1, "policy": {"mode": "direct", "groups": {"readers": {"mode": "deferred"}}}}
    assert target["exposure"] == expected
    url = f"{portable_admin.connector_url}/capabilities?include=exposure"
    assert client.get(url, headers=headers).json()["exposure"] == expected
    grants = client.get("/api/admin/permissions/group-grants?group_id=readers", headers=headers)
    assert grants.json()["grants"] == [
        {"resource": {"kind": "connector", "connector_id": permission_id}, "action": "access"},
    ]


def test_portable_exposure_is_saved_under_the_permission_id(portable_admin: PortableAdmin) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    url = f"{portable_admin.connector_url}/capabilities?include=exposure"
    policy = {"mode": "code_mode", "groups": {}}
    response = client.patch(url, headers=headers, json={"operations": [
        {"operation": "set_tool_exposure", "policy": policy, "expected_revision": 0},
    ]})
    assert response.status_code == 200
    expected = {"revision": 1, "policy": policy}
    assert response.json()["exposure"] == expected
    assert client.get(url, headers=headers).json() == response.json()
    assert client.portal is not None
    store = ExposureStore(portable_admin.runtime.database)
    state = client.portal.call(store.get, f"connector:{portable_permission_id(portable_admin.connector_id)}")
    assert state.model_dump() == expected


def test_delete_removes_a_configured_published_connector_without_drafts_or_mcp_auth(
    portable_admin: PortableAdmin, settings: APISettings,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    assert client.post(f"{portable_admin.connector_url}/publish", headers=headers).status_code == 200
    saved = client.patch(f"{portable_admin.connector_url}/capabilities", headers=headers, json={"operations": [
        activate("tool", "probe", "enabled"), invocation_policy("probe", "ask", 0),
        {"operation": "set_capability_description", "description": "Curated probe", "expected_revision": 0},
    ]})
    assert saved.status_code == 200
    assert saved.json()["description"]["effective_description"] == "Curated probe"
    assert saved.json()["tools"] == [_tool_configuration("probe", "enabled", "ask", 1)]
    set_portable_authoring(client, False, headers)
    settings.mcp.auth_mode = "none"

    deleted = client.delete(portable_admin.connector_url, headers=headers)

    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get(_PORTABLE_INVENTORY, headers=headers).json() == {"items": [{"kind": "portable", "status": "available", "connectors": []}]}
    assert client.get(portable_admin.url, headers=headers).status_code == 404
    missing = client.delete(portable_admin.connector_url, headers=headers)
    assert missing.status_code == 404
    assert missing.json() == {"detail": {"code": "portable_connector_not_found"}}
    assert client.portal is not None
    client.portal.call(_assert_shared_state_removed, portable_admin.runtime.database, portable_admin.connector_id)


async def _assert_shared_state_removed(database: Database, connector_id: UUID) -> None:
    permission_id = portable_permission_id(connector_id)
    publication = await create_connector_publishing_store(database)
    assert not await publication.was_previously_published(permission_id)
    activation = await create_capability_activation_store(database)
    assert await activation.get_connector_statuses("portable", permission_id, "tool") == {}
    policy = DatabaseConnectorInvocationPolicyStore(database)
    assert await policy.get(ConnectorInvocationPolicyKey("portable", permission_id, "probe")) is None
    override = await ConfiguredConnectorCapabilityDescriptionOverrideStoreFactory(database).create()
    key = ConnectorCapabilityDescriptionKey(kind="portable", connector_id=permission_id)
    assert await override.get(key) == SystemCapabilityDescription(key=key, revision=0)


def test_delete_returns_503_and_retains_connector_when_event_write_fails(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    saved = client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers)
    assert saved.status_code == 200

    async def fail_event(_session: DatabaseSession, _connector_id: UUID) -> Never:
        raise PersistenceOperationError("private storage details")

    monkeypatch.setattr(deletion_store, "emit_discovery_change", fail_event)
    refused = client.delete(portable_admin.connector_url, headers=headers)

    assert refused.status_code == 503
    assert refused.json() == {"detail": {"code": "portable_connector_deletion_unconfirmed"}}
    assert client.get(portable_admin.url, headers=headers).json() == saved.json()


def test_delete_does_not_confirm_an_unknown_result(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def delete_without_result(
        _deletion: deletion_store.DatabaseManagedConnectorDeletion, _connector_id: UUID,
    ) -> None:
        return None

    monkeypatch.setattr(deletion_store.DatabaseManagedConnectorDeletion, "delete", delete_without_result)
    with pytest.raises(RuntimeError, match="Portable connector deletion returned an invalid result"):
        portable_admin.client.delete(portable_admin.connector_url, headers=_headers("umbod-admins"))


def test_delete_returns_catalog_unavailable_when_connector_read_fails(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_connector_read(_session: DatabaseSession, _connector_id: UUID) -> Never:
        raise PersistenceOperationError("private storage details")

    monkeypatch.setattr(deletion_store, "read_managed_connector", fail_connector_read)
    client = portable_admin.client
    headers = _headers("umbod-admins")

    refused = client.delete(portable_admin.connector_url, headers=headers)

    assert refused.status_code == 503
    assert refused.json() == {"detail": {"code": "portable_connector_catalog_unavailable"}}
    assert client.get(portable_admin.url, headers=headers).status_code == 200


@pytest.mark.parametrize("failure", [PersistenceOperationError, OSError])
def test_delete_rolls_back_state_and_outbox_when_transaction_exit_fails(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch, failure: type[Exception],
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    saved = client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers)
    assert saved.status_code == 200
    assert client.portal is not None
    database = portable_admin.runtime.database
    events = DatabaseEventStream(database)
    before = client.portal.call(events.list_after, 0, 100)
    original_session = database.session

    @asynccontextmanager
    async def failed_commit(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        assert mode is TransactionMode.SERIALIZED_WRITE
        async with original_session(mode=mode) as session:
            yield session
            raise failure("private storage details")

    with monkeypatch.context() as patch:
        patch.setattr(database, "session", failed_commit)
        if failure is PersistenceOperationError:
            refused = client.delete(portable_admin.connector_url, headers=headers)
            assert refused.status_code == 503
            assert refused.json() == {"detail": {"code": "portable_connector_deletion_unconfirmed"}}
        else:
            with pytest.raises(OSError, match="private storage details"):
                client.delete(portable_admin.connector_url, headers=headers)

    assert client.get(portable_admin.url, headers=headers).json() == saved.json()
    assert client.portal.call(events.list_after, 0, 100) == before


@pytest.mark.parametrize("grant_kind", ["connector", "tool"])
def test_delete_rejects_existing_grants_without_removing_them(portable_admin: PortableAdmin, grant_kind: str) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    permission_id = portable_permission_id(portable_admin.connector_id)
    permissions = GroupPermissionSet(
        group_id="operators",
        connector_ids=(permission_id,) if grant_kind == "connector" else (),
        capabilities=(ConnectorCapabilityRef(permission_id, "tool", "probe"),) if grant_kind == "tool" else (),
    )
    assert client.portal is not None
    database = portable_admin.runtime.database
    client.portal.call(_enable_portable_grants, database, permissions)
    saved = client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers)
    assert saved.status_code == 200
    events = DatabaseEventStream(database)
    before = client.portal.call(events.list_after, 0, 100)

    refused = client.delete(portable_admin.connector_url, headers=headers)

    assert refused.status_code == 409
    assert refused.json() == {"detail": {"code": "portable_connector_has_grants"}}
    assert client.get(portable_admin.url, headers=headers).json() == saved.json()
    assert client.portal.call(_read_portable_grant, database, permissions.group_id) == permissions
    assert client.portal.call(events.list_after, 0, 100) == before


async def _enable_portable_grants(database: Database, permissions: GroupPermissionSet) -> None:
    store = await create_group_permission_store(database)
    await store.update_group_permissions(permission_grants(
        permissions.group_id, permissions.connector_ids, permissions.capabilities,
    ))


async def _read_portable_grant(database: Database, group_id: str) -> GroupPermissionSet:
    store = await create_group_permission_store(database)
    return await store.list_group_permissions(group_id)


def test_proposed_configuration_check_uses_unsaved_values_without_touching_live_state(
    portable_admin: PortableAdmin,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    check = f"{portable_admin.url}/validations"
    configuration = {"configuration": _VALID}
    response = client.post(check, json=configuration, headers=headers)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"valid": True, "message": None, "field_messages": {}}
    assert client.get(portable_admin.url, headers=headers).json()["configured"] is False
    assert client.put(portable_admin.url, json=configuration, headers=headers).status_code == 200
    assert client.post(f"{portable_admin.connector_url}/publish", headers=headers).status_code == 200
    runtime = f"{portable_admin.connector_url}/runtime"
    before = client.get(runtime, headers=headers).json()
    assert before["ready"] and before["published"]
    assert client.portal is not None
    readiness = DatabaseManagedPortableReadinessStore(portable_admin.runtime.database)
    before_generation = client.portal.call(readiness.read_ready_configuration, portable_admin.connector_id)

    rejected = client.post(check, json={"configuration": {**_VALID, "mode": "review"}}, headers=headers)
    assert rejected.status_code == 200
    assert rejected.json() == {
        "valid": False,
        "message": "Correct the highlighted setting.",
        "field_messages": {"mode": "Choose an allowed operating mode."},
    }
    assert client.get(portable_admin.url, headers=headers).json()["values"] == _VALID
    assert client.get(runtime, headers=headers).json() == before
    assert client.portal.call(readiness.read_ready_configuration, portable_admin.connector_id) == before_generation


def test_proposed_configuration_rejection_without_diagnostics_has_no_backend_fallback(settings: APISettings) -> None:
    with _portable_admin(settings, check_body="return ConfigurationCheckResult.invalid()") as admin:
        response = admin.client.post(f"{admin.url}/validations", json={"configuration": _VALID}, headers=_headers("umbod-admins"))
        assert response.status_code == 200
        assert response.json() == {"valid": False, "message": None, "field_messages": {}}


def test_proposed_configuration_check_maps_unsupported_handler_return_to_unavailable(settings: APISettings) -> None:
    with _portable_admin(settings, check_body="return False") as admin:
        headers = _headers("umbod-admins")
        response = admin.client.post(f"{admin.url}/validations", json={"configuration": _VALID}, headers=headers)
        assert response.status_code == 503
        assert response.json() == {"detail": {"code": "portable_runtime_unavailable"}}
        assert admin.client.get(admin.url, headers=headers).json()["configured"] is False


def test_proposed_configuration_check_uses_admin_boundary_and_sanitized_validation(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    check = f"{portable_admin.url}/validations"
    headers = _headers("umbod-admins")
    denied = client.post(check, json={"configuration": _VALID}, headers=_headers("members"))
    assert denied.status_code == 403

    async def unexpected(_runtime: AdminPortableRuntime, _source: str) -> PreparedPortableConnector:
        raise RuntimeError("private source or proposed configuration")

    monkeypatch.setattr(AdminPortableRuntime, "prepare", unexpected)
    invalid = client.post(check, json={"configuration": {**_VALID, "mode": "private-value"}}, headers=headers)
    assert invalid.status_code == 422
    assert invalid.json() == {"detail": {"code": "invalid_choice", "field": "mode"}}
    unavailable = client.post(check, json={"configuration": _VALID}, headers=headers)
    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": {"code": "portable_runtime_unavailable"}}


def test_proposed_check_distinguishes_an_incompatible_pinned_manifest_from_an_outage(settings: APISettings) -> None:
    with _portable_admin(settings, unsupported_output_schema=True) as admin:
        headers = _headers("umbod-admins")
        response = admin.client.post(f"{admin.url}/validations", json={"configuration": _VALID}, headers=headers)
        assert response.status_code == 409
        assert response.json() == {"detail": {"code": "portable_runtime_not_eligible", "reason": "unsupported_inventory"}}
        assert admin.client.get(admin.url, headers=headers).json()["configured"] is False


def test_first_publication_returns_sanitized_503_when_runtime_preparation_fails(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200

    async def unavailable(_runtime: AdminPortableRuntime, _source: str) -> PreparedPortableConnector:
        raise PortableExecutionError("private sandbox preparation failure")

    monkeypatch.setattr(AdminPortableRuntime, "prepare", unavailable)

    response = client.post(f"{portable_admin.connector_url}/publish", headers=headers)

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "portable_runtime_unavailable"}}
    assert client.get(f"{portable_admin.connector_url}/runtime", headers=headers).json()["published"] is False


def test_publish_retry_does_not_invalidate_ready_configuration(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    publication = f"{portable_admin.connector_url}/publish"
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    assert client.post(publication, headers=headers).status_code == 200

    async def unavailable(_runtime: AdminPortableRuntime, _source: str) -> PreparedPortableConnector:
        raise RuntimeError("Temporary sandbox outage")

    monkeypatch.setattr(AdminPortableRuntime, "prepare", unavailable)
    assert client.post(publication, headers=headers).status_code == 200
    assert client.get(f"{portable_admin.connector_url}/runtime", headers=headers).json()["ready"] is True


def test_published_configuration_replacement_rechecks_without_resetting_activation(
    portable_admin: PortableAdmin,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    publication = f"{portable_admin.connector_url}/publish"
    activation = portable_admin.tools_url
    runtime = f"{portable_admin.connector_url}/runtime"
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    assert client.post(publication, headers=headers).status_code == 200
    assert client.patch(activation, json=_activation("probe", "enabled"), headers=headers).status_code == 200

    replacement = client.put(
        portable_admin.url, json={"configuration": {**_VALID, "mode": "review"}}, headers=headers,
    )

    assert replacement.status_code == 200
    rejected = client.get(runtime, headers=headers)
    assert "Correct the highlighted setting." not in rejected.text
    assert rejected.json()["diagnostic"] == "rejected"
    assert rejected.json()["published"] is True
    assert rejected.json()["ready"] is False
    assert rejected.json()["tools"][0]["enabled"] is True
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    restored = client.get(runtime, headers=headers).json()
    assert restored["published"] is True
    assert restored["ready"] is True
    assert restored["tools"][0]["enabled"] is True


def test_missing_pinned_source_reports_safe_guidance_without_hiding_tools(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    assert client.post(f"{portable_admin.connector_url}/publish", headers=headers).status_code == 200

    async def absent(_reader: DatabasePinnedPortableSourceReader, _connector_id: UUID) -> PinnedPortableHttpTargets:
        raise PinnedPortableSourceUnavailable("private revision provenance")

    monkeypatch.setattr(DatabasePinnedPortableSourceReader, "read_pinned_http_targets", absent)
    state = client.get(f"{portable_admin.connector_url}/runtime", headers=headers)
    assert state.json()["diagnostic"] == "pinned_source_unavailable"
    assert state.json()["published"] is True and state.json()["ready"] is False
    assert "private revision" not in state.text
    assert client.get(portable_admin.tools_url, headers=headers).json()["tools_status"] == "available"
    checked = client.post(f"{portable_admin.url}/validations", headers=headers, json={"configuration": _VALID})
    assert checked.status_code == 409
    assert checked.json() == {"detail": {"code": "portable_runtime_not_eligible", "reason": "pinned_source_unavailable"}}
    assert client.post(f"{portable_admin.connector_url}/unpublish", headers=headers).status_code == 200


def test_runtime_reads_do_not_prepare_or_execute_source(
    portable_admin: PortableAdmin,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200

    async def disallowed_preparation(_runtime: AdminPortableRuntime, _source: str) -> PreparedPortableConnector:
        pytest.fail("Reading runtime state must not prepare source")

    monkeypatch.setattr(AdminPortableRuntime, "prepare", disallowed_preparation)

    runtime = client.get(f"{portable_admin.connector_url}/runtime", headers=headers)
    activation = client.get(portable_admin.tools_url, headers=headers)

    assert runtime.status_code == 200
    assert runtime.json()["can_publish"] is True
    assert runtime.json()["ready"] is False
    assert activation.status_code == 200
    assert activation.json()["tools"] == [
        _tool_configuration(
            tool["operation_name"], "enabled" if tool["enabled"] else "disabled",
            tool["invocation_mode"], tool["policy_revision"],
        )
        for tool in runtime.json()["tools"]
    ]


def test_unavailable_inventory_exposes_no_tools_or_publication_action(
    portable_admin: PortableAdmin,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def read_inventory(_store: DatabaseManagedConnectorCatalogStore, _id: UUID) -> ManagedToolInventory:
        return ManagedToolInventoryUnavailable.NOT_SAVED

    monkeypatch.setattr(DatabaseManagedConnectorCatalogStore, "read_tool_inventory", read_inventory)
    headers = _headers("umbod-admins")
    client = portable_admin.client
    runtime = client.get(f"{portable_admin.connector_url}/runtime", headers=headers)
    inventory = client.get(portable_admin.tools_url, headers=headers)

    assert inventory.json() == {
        "connector_kind": "portable", "connector_id": str(portable_admin.connector_id),
        "tools_status": "unavailable", "discovered_at": None, "tools": [],
    }
    assert runtime.status_code == inventory.status_code == 200
    assert runtime.json()["tools"] == inventory.json()["tools"] == []
    assert runtime.json()["can_publish"] is False


@pytest.mark.parametrize("path", ["runtime", "capabilities?include=tools"])
def test_tool_settings_read_sanitizes_policy_store_failure(
    portable_admin: PortableAdmin,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    async def unavailable(
        _store: DatabaseConnectorInvocationPolicyStore,
        _keys: tuple[ConnectorInvocationPolicyKey, ...],
    ) -> tuple[ConnectorInvocationPolicyRecord | None, ...]:
        raise RuntimeError("private policy lookup failure")

    monkeypatch.setattr(DatabaseConnectorInvocationPolicyStore, "list", unavailable)
    response = portable_admin.client.get(f"{portable_admin.connector_url}/{path}", headers=_headers("umbod-admins"))

    assert response.status_code == 503
    assert response.json() == {"detail": {"code": "portable_runtime_unavailable"}}


def test_unaddressable_tool_keeps_declaration_but_blocks_publication(settings: APISettings) -> None:
    with _portable_admin(settings, "probe/not-addressable") as portable_admin:
        client = portable_admin.client
        headers = _headers("umbod-admins")
        assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200

        runtime = client.get(f"{portable_admin.connector_url}/runtime", headers=headers)
        rejected = client.post(
            f"{portable_admin.connector_url}/publish", headers=headers,
        )

        assert runtime.status_code == 200
        assert runtime.json()["supported"] is False
        assert runtime.json()["can_publish"] is False
        assert client.get(portable_admin.tools_url, headers=headers).json()["tools"][0]["name"] == "probe/not-addressable"
        assert rejected.status_code == 409


@pytest.mark.parametrize(("second_change", "code"), [
    (activate("tool", "probe", "disabled"), "duplicate_target"),
    ({**activate("tool", "other", "enabled"), "invocation_mode": "ask"}, "invalid_capability_request"),
])
def test_invalid_activation_batch_does_not_apply_valid_items(
    validation_admin: PortableAdmin, second_change: dict[str, str], code: str,
) -> None:
    headers = _headers("umbod-admins")
    activation = validation_admin.tools_url
    response = validation_admin.client.patch(activation, headers=headers, json={"operations": [
        activate("tool", "probe", "enabled"),
        second_change,
    ]})

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": code}}
    current = validation_admin.client.get(activation, headers=headers).json()
    assert current["tools"] == [_tool_configuration("probe", "disabled", "direct", 0)]


@pytest.mark.parametrize("unsupported_deployment", [False, True])
def test_unknown_tool_rejects_batch_before_runtime_eligibility_without_mutation(
    settings: APISettings, validation_admin: PortableAdmin, unsupported_deployment: bool,
) -> None:
    if unsupported_deployment:
        settings.mcp.auth_mode = "none"
    headers = _headers("umbod-admins")
    activation = validation_admin.tools_url

    response = validation_admin.client.patch(activation, headers=headers, json={"operations": [
        activate("tool", "probe", "enabled"), invocation_policy("probe", "ask", 0),
        activate("tool", "Probe", "enabled"),
    ]})

    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "portable_tool_not_found"}}
    current = validation_admin.client.get(activation, headers=headers).json()
    assert current["tools"] == [_tool_configuration("probe", "disabled", "direct", 0)]


def test_patch_returns_its_own_policy_even_if_another_admin_changes_it_immediately_after_commit(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = portable_admin.runtime.database
    original_session = database.session
    key = ConnectorInvocationPolicyKey("portable", portable_permission_id(portable_admin.connector_id), "probe")

    @asynccontextmanager
    async def competing_write(*, mode: TransactionMode) -> AsyncIterator[DatabaseSession]:
        async with original_session(mode=mode) as session:
            yield session
        if mode == TransactionMode.SERIALIZED_WRITE:
            async with original_session(mode=mode) as session:
                await compare_and_set_invocation_policies(session, (ConnectorInvocationPolicyUpdate(key, "direct", 1),))

    headers = _headers("umbod-admins")
    monkeypatch.setattr(database, "session", competing_write)
    response = portable_admin.client.patch(portable_admin.tools_url, headers=headers, json={
        "operations": [invocation_policy("probe", "ask", 0)],
    })
    assert response.status_code == 200
    assert response.json()["tools"] == [_tool_configuration("probe", "disabled", "ask", 1)]
    current = portable_admin.client.get(portable_admin.tools_url, headers=headers).json()
    assert current["tools"] == [_tool_configuration("probe", "disabled", "direct", 2)]


def test_failed_capability_event_rolls_back_portable_patch_and_returns_private_unavailability(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    reject_database_event_appends(
        portable_admin.runtime.database, monkeypatch, event_types=("connector.capability_activation.changed",),
    )
    headers = _headers("umbod-admins")
    response = portable_admin.client.patch(portable_admin.tools_url, headers=headers, json={
        "operations": [activate("tool", "probe", "enabled"), invocation_policy("probe", "ask", 0)],
    })
    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "portable_runtime_unavailable"}}
    current = portable_admin.client.get(portable_admin.tools_url, headers=headers).json()
    assert current["tools"] == [_tool_configuration("probe", "disabled", "direct", 0)]


def test_activation_preparation_timeout_returns_sanitized_503_without_mutation(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    activation = portable_admin.tools_url
    before = client.get(activation, headers=headers)
    assert before.status_code == 200

    async def timed_out(_runtime: AdminPortableRuntime, _source: str) -> PreparedPortableConnector:
        raise PortableExecutionTimeout("private sandbox timeout detail")

    monkeypatch.setattr(AdminPortableRuntime, "prepare", timed_out)
    response = client.patch(activation, headers=headers, json=_activation("probe", "enabled"))

    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "portable_runtime_unavailable"}}
    assert client.get(activation, headers=headers).json() == before.json()


def test_activation_incompatible_pinned_manifest_returns_preparation_conflict(settings: APISettings) -> None:
    with _portable_admin(settings, unsupported_output_schema=True) as admin:
        headers = _headers("umbod-admins")
        activation = admin.tools_url
        before = admin.client.get(activation, headers=headers)
        assert before.status_code == 200

        response = admin.client.patch(activation, headers=headers, json=_activation("probe", "enabled"))

        assert response.status_code == 409
        assert response.json() == {"detail": {"code": "portable_runtime_not_eligible", "reason": "preparation_failed"}}
        assert admin.client.get(activation, headers=headers).json() == before.json()


def test_nonfinite_activation_input_returns_sanitized_validation_error(unseeded_admin: PortableAdminTarget) -> None:
    response = unseeded_admin.client.patch(
        unseeded_admin.tools_url,
        headers={**_headers("umbod-admins"), "Content-Type": "application/json"},
        content=b'{"operations":[{"operation":"set_capability_activation","capability_kind":"tool","capability_key":"probe","activation_status":NaN}]}',
    )
    assert response.status_code == 422
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"detail": {"code": "invalid_capability_request"}}


@pytest.mark.parametrize("action", ["publish", "unpublish"])
def test_portable_publication_rejects_permission_ids(validation_admin: PortableAdmin, action: str) -> None:
    permission_id = portable_permission_id(validation_admin.connector_id)
    response = validation_admin.client.post(f"{_BASE}/{permission_id}/{action}", headers=_headers("umbod-admins"))

    assert response.status_code == 404
    assert response.json() == {"detail": {"code": "portable_connector_not_found"}}


def test_publish_rejects_a_legacy_unpublish_body_without_publishing(validation_admin: PortableAdmin) -> None:
    client = validation_admin.client
    headers = _headers("umbod-admins")
    assert client.put(validation_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    response = client.post(
        f"{validation_admin.connector_url}/publish", headers=headers, json={"published": False},
    )

    assert response.status_code == 422
    assert response.json() == {"detail": {"code": "publication_body_not_allowed"}}
    assert client.get(f"{validation_admin.connector_url}/runtime", headers=headers).json()["published"] is False


def test_unauthenticated_deployment_blocks_enable_and_publish_but_allows_withdrawal(
    settings: APISettings,
    portable_admin: PortableAdmin,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    publication = f"{portable_admin.connector_url}/publish"
    activation = portable_admin.tools_url
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    assert client.post(publication, headers=headers).status_code == 200
    assert client.patch(activation, json=_activation("probe", "enabled"), headers=headers).status_code == 200
    settings.mcp.auth_mode = "none"

    assert client.post(publication, headers=headers).status_code == 409
    assert client.patch(activation, json=_activation("probe", "enabled"), headers=headers).status_code == 409
    withdrawn = client.post(f"{portable_admin.connector_url}/unpublish", headers=headers)
    disabled = client.patch(activation, json=_activation("probe", "disabled"), headers=headers)

    assert withdrawn.status_code == disabled.status_code == 200
    assert withdrawn.json() == {"connector_id": str(portable_admin.connector_id), "publication_status": "unpublished"}
    assert disabled.json()["tools"] == [_tool_configuration("probe", "disabled", "direct", 0)]
    assert client.get(f"{portable_admin.connector_url}/runtime", headers=headers).json() == {
        "supported": False,
        "published": False,
        "ready": False,
        "can_publish": False,
        "diagnostic": "unsupported_deployment",
        "tools": [{"operation_name": "probe", "enabled": False, "can_enable": False, "invocation_mode": "direct", "policy_revision": 0}],
    }


def test_configuration_read_failure_does_not_hide_publication_or_activation_withdrawal(
    portable_admin: PortableAdmin,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    publication = f"{portable_admin.connector_url}/publish"
    activation = portable_admin.tools_url
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    assert client.post(publication, headers=headers).status_code == 200
    assert client.patch(activation, json=_activation("probe", "enabled"), headers=headers).status_code == 200

    async def unavailable(_store: DatabaseManagedPortableReadinessStore, _id: UUID) -> SavedPortableReadiness:
        raise ManagedCatalogUnavailable()

    monkeypatch.setattr(DatabaseManagedPortableReadinessStore, "read_status", unavailable)
    observed = client.get(f"{portable_admin.connector_url}/runtime", headers=headers).json()
    assert observed["published"] is True and observed["ready"] is False
    assert observed["diagnostic"] == "temporarily_unavailable"
    assert observed["tools"][0]["enabled"] is True
    assert client.post(f"{portable_admin.connector_url}/unpublish", headers=headers).json()["publication_status"] == "unpublished"
    assert client.patch(activation, json=_activation("probe", "disabled"), headers=headers).json()["tools"][0]["activation_status"] == "disabled"


@pytest.mark.parametrize("failure_point", ["publication", "pinned_source", "runtime"])
def test_configuration_confirmation_survives_a_followup_runtime_failure(
    portable_admin: PortableAdmin, monkeypatch: pytest.MonkeyPatch, failure_point: str,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    publication = f"{portable_admin.connector_url}/publish"
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    assert client.post(publication, headers=headers).status_code == 200
    updated = {**_VALID, "workspace": "replacement"}

    captured: list[ApplicationFailure] = []
    admin = next(route.app for route in client.app.routes if isinstance(route, Mount) and route.path == "/api/admin")
    admin.dependency_overrides[get_portable_application_failures]().connect("test.portable.recheck", captured.append)

    async def unavailable(_publication: ReadyPortablePublication, _id: UUID) -> bool:
        raise ManagedCatalogUnavailable("private publication state")

    async def missing(_source: DatabasePinnedPortableSourceReader, _id: UUID) -> PinnedPortableBundle:
        raise ManagedConnectorNotFound()

    async def timed_out(
        _runtime: AdminPortableRuntime, _connector: PreparedPortableConnector, _configuration: dict[str, JsonValue],
    ) -> ConnectorConfigurationCheckResult:
        raise PortableExecutionError("Portable connector execution timed out")

    with monkeypatch.context() as patch:
        if failure_point == "publication":
            patch.setattr(ReadyPortablePublication, "is_published", unavailable)
        elif failure_point == "pinned_source":
            patch.setattr(DatabasePinnedPortableSourceReader, "read_pinned_bundle", missing)
        else:
            patch.setattr(AdminPortableRuntime, "check_configuration", timed_out)
        saved = client.put(portable_admin.url, json={"configuration": updated}, headers=headers)

    assert saved.status_code == 200
    assert saved.json()["values"] == updated
    (event,) = captured
    assert event.kind is ApplicationFailureKind.PORTABLE_READINESS_RECHECK
    assert "private publication state" not in repr(event)
    assert client.get(portable_admin.url, headers=headers).json() == saved.json()
    assert client.get(f"{portable_admin.connector_url}/runtime", headers=headers).json()["ready"] is False


def test_readiness_dependency_failure_returns_sanitized_503_without_publication(
    portable_admin: PortableAdmin,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200

    async def unavailable(
        _store: DatabaseManagedPortableReadinessStore, _id: UUID, _generation: UUID,
    ) -> bool:
        raise ManagedCatalogUnavailable("private storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(DatabaseManagedPortableReadinessStore, "record_ready", unavailable)
        rejected = client.post(
            f"{portable_admin.connector_url}/publish", headers=headers,
        )

    assert rejected.status_code == 503
    assert rejected.headers["Cache-Control"] == "no-store"
    assert rejected.json() == {"detail": {"code": "portable_runtime_unavailable"}}
    assert client.get(f"{portable_admin.connector_url}/runtime", headers=headers).json()["published"] is False


def test_publication_guard_rejects_generation_invalidated_before_write(
    portable_admin: PortableAdmin,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = portable_admin.client
    headers = _headers("umbod-admins")
    assert client.put(portable_admin.url, json={"configuration": _VALID}, headers=headers).status_code == 200
    recheck = ManagedPortableReadiness.recheck
    catalog = DatabaseManagedConnectorCatalogStore(portable_admin.runtime.database)

    async def recheck_then_replace(
        readiness: ManagedPortableReadiness, connector_id: UUID,
    ) -> ConfigurationReadinessRecheck:
        result = await recheck(readiness, connector_id)
        if result == "ready":
            await catalog.replace_configuration(connector_id, {**_VALID, "mode": "review"})
        return result

    monkeypatch.setattr(ManagedPortableReadiness, "recheck", recheck_then_replace)

    rejected = client.post(
        f"{portable_admin.connector_url}/publish", headers=headers,
    )

    assert rejected.status_code == 409
    status = client.get(f"{portable_admin.connector_url}/runtime", headers=headers).json()
    assert status["published"] is False
    assert status["ready"] is False
