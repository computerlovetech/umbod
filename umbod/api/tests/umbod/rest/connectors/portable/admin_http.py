import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from inspect import getsource
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from tests.persistence_runtime import create_inmemory_runtime
from tests.support.fastapi_applications import FastApiTestApplicationFactory
from tests.support.portable_admin_applications import portable_admin_application
from tests.umbod.infrastructure.portable_connectors.fixtures import configuration_probe
from umbod.core.connectors.portable.contracts import PortableHttpTarget
from umbod.core.connectors.portable.draft_validation.models import (
    AbsentOutputSchema,
    DeclaredOutputSchema,
    ValidatedManifestSnapshot,
    ValidatedToolSnapshot,
)
from umbod.core.connectors.portable.drafts import (
    AdministratorDraftAuthor,
    DatabaseDraftStore,
    DraftAuthor,
    DraftReceipt,
    DraftRevision,
)
from umbod.core.connectors.portable.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.portable.managed.configuration_schema import (
    inactive_connector_snapshot,
)
from umbod.core.connectors.portable.managed.models import (
    ManagedConnectorReceipt,
    PortableConnectorSubmission,
)
from umbod.core.persistence import PersistenceRuntime
from umbod.rest.dependencies import DEPENDENCY_FACTORIES_STATE_KEY
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.main import create_app_with_dependency_factories
from umbod.rest.settings import APISettings

PORTABLE_BASE = "/api/admin/connectors/portable"
VALID_CONFIGURATION = {"workspace": "demo", "mode": "preview"}
_HTTP_SECRET = "test-portable-configuration-secret"
_CONFIGURATION_CHECK = (
    'if configuration["mode"] == "preview":\n'
    "        return ConfigurationCheckResult.valid()\n"
    '    return ConfigurationCheckResult.invalid(message="Correct the highlighted setting.", field_messages={\n'
    '        "mode": "Choose an allowed operating mode.",\n'
    '        "workspace": "Use " + configuration["workspace"],\n'
    '        "unknown": "Choose a known field.",\n'
    "    })"
)


@dataclass(frozen=True)
class PortableAdminTarget:
    client: TestClient
    runtime: PersistenceRuntime
    connector_id: UUID

    @property
    def connector_url(self) -> str:
        return f"{PORTABLE_BASE}/{self.connector_id}"

    @property
    def url(self) -> str:
        return f"{self.connector_url}/configuration"

    @property
    def tools_url(self) -> str:
        return f"{self.connector_url}/capabilities?include=tools"


@dataclass(frozen=True)
class PortableAdmin(PortableAdminTarget):
    private_revision: DraftReceipt


def actor_headers(group: str) -> dict[str, str]:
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
def portable_admin_client(
    settings: APISettings,
    routes: FastApiTestApplicationFactory | None = None,
) -> Iterator[tuple[TestClient, PersistenceRuntime]]:
    if routes is not None:
        with TestClient(
            portable_admin_application(routes.create(), settings)
        ) as client:
            yield (
                client,
                client.app_state[DEPENDENCY_FACTORIES_STATE_KEY].persistence_runtime,
            )
        return
    runtime = create_inmemory_runtime()
    factories = ConnectorApiDependencyFactories.from_settings(settings, runtime, [])
    with TestClient(
        create_app_with_dependency_factories(factories),
        base_url=settings.endpoints.site_base_url,
    ) as client:
        yield client, runtime


@pytest.fixture
def unseeded_admin(settings: APISettings) -> Iterator[PortableAdminTarget]:
    with portable_admin_client(settings) as (client, runtime):
        yield PortableAdminTarget(client, runtime, uuid4())


@pytest.fixture
def portable_admin(settings: APISettings) -> Iterator[PortableAdmin]:
    with seeded_portable_admin(settings) as admin:
        yield admin


@contextmanager
def seeded_portable_admin(
    settings: APISettings,
    operation_name: str = "probe",
    *,
    additional_operation: str | None = None,
    unsupported_output_schema: bool = False,
    http_targets: dict[str, str | PortableHttpTarget] | None = None,
    check_body: str = _CONFIGURATION_CHECK,
    token_headers: dict[str, str] | None = None,
    routes: FastApiTestApplicationFactory | None = None,
) -> Iterator[PortableAdmin]:
    manifest = configuration_probe.connector.manifest()
    tool = manifest["tools"][0]
    operation_names = (
        (operation_name, additional_operation)
        if additional_operation
        else (operation_name,)
    )
    snapshot_operations = (
        {
            "find": {
                "target": "issues",
                "method": "GET",
                "path": ["issues"],
                "headers": {
                    name: {"source": "token", "slot": slot}
                    for slot, name in token_headers.items()
                },
            },
        }
        if token_headers
        else {}
    )
    snapshot = inactive_connector_snapshot(
        ValidatedManifestSnapshot(
            manifest_version=manifest["manifest_version"],
            http_targets=http_targets
            if http_targets is not None
            else manifest["http_targets"],
            http_operations=snapshot_operations,
            connector_id=manifest["connector_id"],
            display_name=manifest["display_name"],
            description=manifest["description"],
            capability_description=manifest["capability_description"],
            configuration_schema_json=json.dumps(manifest["configuration_schema"]),
            tools=tuple(
                ValidatedToolSnapshot(
                    operation_name=name,
                    description=tool["description"],
                    input_schema=tool["input_schema"],
                    output_schema=(
                        DeclaredOutputSchema(
                            state="declared", json_schema=tool["output_schema"]
                        )
                        if "output_schema" in tool
                        else AbsentOutputSchema(state="absent")
                    ),
                )
                for name in operation_names
            ),
        )
    )
    source = (
        getsource(configuration_probe)
        .replace(
            'raise RuntimeError("Configuration check must not run for the inactive fixture")',
            check_body,
        )
        .replace('name="probe"', f'name="{operation_name}"')
    )
    if http_targets:
        source = source.replace(
            "http_targets={}",
            f"http_targets={http_targets!r}",
        )
    if token_headers:
        source = source.replace(
            "    configuration={",
            f"    http_operations={snapshot_operations!r},\n    configuration={{",
        )
    if unsupported_output_schema:
        source = source.replace(
            '    name="probe",',
            '    name="probe",\n    output_schema={"type": "string", "pattern": "^probe$"},',
        )
    if additional_operation:
        declaration = source[source.index("@connector.tool(") :]
        source += "\n\n" + declaration.replace(
            f'name="{operation_name}"', f'name="{additional_operation}"'
        ).replace(
            "def probe(",
            f"def {additional_operation}(",
        )
    revision = DraftReceipt(uuid4(), uuid4(), sha256(source.encode()).hexdigest())
    author = DraftAuthor("test-issuer", "private-author")
    submission = PortableConnectorSubmission(
        revision, "private-profile", snapshot, submitted_by=author
    )
    with portable_admin_client(settings, routes) as (client, runtime):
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


def configuration_changes(admin: PortableAdmin, **targets: object) -> dict[str, object]:
    response = admin.client.get(admin.url, headers=actor_headers("umbod-admins"))
    return changes_from_form(response, **targets)


def changes_from_form(response: Response, **targets: object) -> dict[str, object]:
    form = response.raise_for_status().json()
    auth = form["http_authentication"]
    return {
        "expected_http_versions": {
            item["target_id"]: item["version"]
            for item in auth["targets"]
            if item["target_id"] in targets and "version" in item
        },
        "expected_active_revision_id": auth["active_revision_id"],
        "expected_revision": form["revision"],
        "configuration": VALID_CONFIGURATION,
        "http_targets": targets,
    }
