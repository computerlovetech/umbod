from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID

import pytest

from tests.support.capability_operations import activate, invocation_policy
from tests.support.connector_grant_http import patch_connector_grants, register_group, request_connector_grant_patch
from tests.support.sdk_configuration import save_settings
from tests.umbod.rest.connectors.sdk.admin_http import (
    SdkAdminTarget, actor_headers, sdk_admin_client, settings as settings,
)
from umbod.core.connectors.sdk.draft_validation import SdkDraftValidation
from umbod.core.connectors.sdk.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, SdkConnectorDrafts
from umbod.core.connectors.sdk.installed.models import InstalledPackage, InstalledSelection, ReconcileResult
from umbod.core.connectors.sdk.installed.service import reconcile_installed
from umbod.core.connectors.sdk.managed import DatabaseManagedConnectorStore
from umbod.core.connectors.sdk.managed.catalog_store import DatabaseManagedConnectorCatalogStore
from umbod.core.connectors.sdk.managed.models import ManagedConnectorReceipt
from umbod.core.connectors.sdk.managed.service import SdkConnectorSubmit
from umbod.core.connectors.sdk.source import ConnectorSource
from umbod.core.identity.sdk import sdk_permission_id
from umbod.core.persistence import Database
from umbod.infrastructure import open_sdk_draft_validator
from umbod.rest.settings import APISettings


_READS = """
from umbod_sdk.connectors import Connector, ConfigurationCheckResult, UploadedFile
from umbod_sdk.connectors.http import HttpContext

empty = {"type": "object", "properties": {}, "additionalProperties": False}
connector = Connector(
    id="library", name="Library", description="Browse books.", capability_description="Read books.",
    configuration=empty, http_targets={},
)

@connector.configuration_check
async def check(*, configuration: dict[str, object], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()

@connector.prompt(name="browse", description="Browse titles.", input_schema={
    "type": "object", "properties": {"title": {"type": "string"}}, "additionalProperties": False,
})
async def prompt(*, configuration: dict[str, object], context: HttpContext, title: str = "all") -> str:
    return title

@connector.resource("docs://library", name="overview", description="Overview.", input_schema=empty)
async def overview(*, configuration: dict[str, object], context: HttpContext) -> str:
    return "Overview"

@connector.resource("docs://library/{book}", name="detail", description="Book details.", input_schema={
    "type": "object", "properties": {"book": {"type": "string"}}, "required": ["book"], "additionalProperties": False,
})
async def detail(*, configuration: dict[str, object], context: HttpContext, book: str) -> str:
    return book
"""
_TOOLS = """
@connector.tool(name="browse", description="List books.", input_schema=empty, output_schema={"type": "string"})
async def browse(*, configuration: dict[str, object], context: HttpContext) -> str:
    return "Books"

@connector.tool(name="upload", description="Upload a book.", upload="file")
async def upload(*, configuration: dict[str, object], context: HttpContext, file: UploadedFile) -> str:
    return file.filename
"""


@dataclass(frozen=True)
class _Package:
    source: str

    def read(self, package: InstalledPackage) -> dict[str, ConnectorSource]:
        return {package.directories[0]: self.source}


async def _submit(database: Database, origin: str, source: str) -> UUID:
    async with open_sdk_draft_validator(max_processes=1, deadline_seconds=8.0) as validator:
        if origin == "installed":
            package = InstalledPackage("example-library", "/private/library.dist-info", ("library",))
            result = await reconcile_installed(database, InstalledSelection(1, (package,)), validator, _Package(source))
            assert result is ReconcileResult.APPLIED
            connector, = await DatabaseManagedConnectorCatalogStore(database).list_connectors()
            return connector.connector_id
        author = AdministratorDraftAuthor(DraftAuthor("issuer", "author"))
        drafts = SdkConnectorDrafts(DatabaseDraftStore(database))
        revision = await drafts.create(author, source)
        service = SdkConnectorSubmit(
            drafts, lambda: SdkDraftValidation(drafts, validator, 1), DatabaseManagedConnectorStore(database),
        )
        receipt = await service.submit(author, revision.draft_id, revision.revision_id)
        assert isinstance(receipt, ManagedConnectorReceipt)
        return receipt.connector_id


@pytest.fixture(params=["installed", "mcp"])
def origin(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def mixed(settings: APISettings, origin: str) -> Iterator[SdkAdminTarget]:
    settings.mcp.tool_exposure_default_mode = "code_mode"
    with sdk_admin_client(settings) as (client, runtime):
        assert client.portal is not None
        connector = client.portal.call(_submit, runtime.database, origin, _READS + _TOOLS)
        yield SdkAdminTarget(client, runtime, connector)


def test_tool_less_publication_and_template_grants_use_original_identity(settings: APISettings, origin: str) -> None:
    with sdk_admin_client(settings) as (client, runtime):
        assert client.portal is not None
        connector = client.portal.call(_submit, runtime.database, origin, _READS)
        admin = SdkAdminTarget(client, runtime, connector)
        headers = actor_headers("umbod-admins")
        client.portal.call(save_settings, runtime.database, connector, {})
        client.post(f"{admin.connector_url}/publish", headers=headers).raise_for_status()
        assert client.get(f"{admin.connector_url}/runtime", headers=headers).json()["tools"] == []
        url = f"{admin.connector_url}/capabilities"
        template = "docs://library/{book}"
        capability = {
            "connector_id": sdk_permission_id(connector), "capability_kind": "resource_template",
            "capability_key": template,
        }
        grant = {**capability, "permission_status": "enabled"}
        register_group(client, "readers", headers=headers)
        grants_url = "/api/admin/permissions/group-grants?group_id=readers"
        catalogue = client.get(grants_url, headers=headers).raise_for_status()
        patch_headers = {**headers, "Group-Instance": catalogue.headers["Group-Instance"]}
        accepted = client.patch(grants_url, headers=patch_headers, json={
            "operation": "patch_connectors", "capabilities": [grant],
        })
        assert accepted.status_code == 204
        reader = actor_headers("readers")
        assert client.get("/api/me/connectors", headers=reader).json()["connectors"] == []
        result = client.patch(url, headers=headers, json={"operations": [
            activate("resource_template", template, "enabled"), activate("resource", "docs://library", "enabled"),
        ]}).raise_for_status().json()
        assert {item["uri"] for item in result["resources"]} == {template, "docs://library"}
        visible, = client.get("/api/me/connectors", headers=reader).json()["connectors"]
        assert visible["capabilities"] == [{
            "kind": "resource_template", "key": template, "name": "detail", "description": "Book details.",
        }]
        original = [{"resource": {"kind": "connector_capability", **capability}, "action": "use"}]
        for key in ("detail", "docs://library/book", "docs://library"):
            refused = client.patch(grants_url, headers=patch_headers, json={
                "operation": "patch_connectors", "capabilities": [{**grant, "capability_key": key}],
            })
            assert refused.status_code == 404
            assert refused.json() == {"detail": {"code": "connector_capability_not_found"}}
            assert client.get(grants_url, headers=headers).raise_for_status().json()["grants"] == original


def test_same_named_prompt_is_independent_of_tool_activation_and_ask(mixed: SdkAdminTarget) -> None:
    client = mixed.client
    headers = actor_headers("umbod-admins")
    url = f"{mixed.connector_url}/capabilities"
    result = client.patch(url, headers=headers, json={"operations": [
        activate("prompt", "browse", "enabled"), invocation_policy("browse", "ask", 0),
    ]}).raise_for_status().json()
    assert result["prompts"] == [{
        "name": "browse", "description": "Browse titles.", "activation_status": "enabled",
        "arguments": [{"name": "title", "description": "", "required": False}],
    }]
    tool = next(item for item in result["tools"] if item["name"] == "browse")
    assert tool["activation_status"] == "disabled"
    assert tool["invocation_mode"] == "ask"
    assert tool["output_schema"] == {"type": "string"}
    assert client.portal is not None
    client.portal.call(save_settings, mixed.runtime.database, mixed.connector_id, {})
    client.post(f"{mixed.connector_url}/publish", headers=headers).raise_for_status()
    register_group(client, "readers", headers=headers)
    grant = {
        "connector_id": sdk_permission_id(mixed.connector_id), "capability_key": "browse", "permission_status": "enabled",
    }
    patch_connector_grants(client, "readers", {"capabilities": [{**grant, "capability_kind": "tool"}]}, headers=headers)
    reader = actor_headers("readers")
    assert client.get("/api/me/connectors", headers=reader).json()["connectors"] == []
    patch_connector_grants(client, "readers", {"capabilities": [{**grant, "capability_kind": "prompt"}]}, headers=headers)
    visible, = client.get("/api/me/connectors", headers=reader).json()["connectors"]
    assert visible["capabilities"] == [{"name": "browse", "kind": "prompt", "key": "browse", "description": "Browse titles."}]


def test_inactive_upload_forces_direct_for_connector_and_group_exposure(mixed: SdkAdminTarget) -> None:
    client = mixed.client
    headers = actor_headers("umbod-admins")
    register_group(client, "readers", headers=headers)
    url = f"{mixed.connector_url}/capabilities?include=exposure"
    identity = sdk_permission_id(mixed.connector_id)
    targets = client.get("/api/admin/permissions/assignable-targets?include=exposure", headers=headers).json()
    target, = targets["connectors"]
    assert target["direct_only"] is True
    assert target["exposure"] == {"revision": 0, "policy": {"mode": "direct", "groups": {}}}
    assert client.get(url, headers=headers).json()["exposure"] == target["exposure"]
    for mode in ("deferred", "code_mode"):
        global_change = client.patch(url, headers=headers, json={"operations": [{
            "operation": "set_tool_exposure", "expected_revision": 0, "policy": {"mode": mode, "groups": {}},
        }]})
        assert global_change.status_code == 422
        assert global_change.json() == {"detail": {"code": "direct_tools_required"}}
        denied = client.patch(url, headers=headers, json={"operations": [{
            "operation": "set_tool_exposure", "expected_revision": 0,
            "policy": {"mode": "direct", "groups": {"readers": {"mode": mode}}},
        }]})
        assert denied.status_code == 422
        assert denied.json() == {"detail": {"code": "direct_tools_required"}}
        rejected = request_connector_grant_patch(client, "readers", {
            "capabilities": [{
                "connector_id": identity, "capability_kind": "tool", "capability_key": "browse", "permission_status": "enabled",
            }],
            "exposures": [{"connector_id": identity, "expected_revision": 0, "mode": mode}],
        }, headers=headers)
        assert rejected.json() == {"detail": {"code": "direct_tools_required"}}
    assert client.get("/api/admin/permissions/group-grants?group_id=readers", headers=headers).json()["grants"] == []
    assert client.get(url, headers=headers).json()["exposure"] == target["exposure"]
