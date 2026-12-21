from collections.abc import Callable
from pathlib import Path
from time import time
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastmcp import Client
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.oauth_proxy.models import JTIMapping, UpstreamTokenSet
from fastmcp.server.auth.providers.google import GoogleProvider
from key_value.aio.stores.memory import MemoryStore
from mcp.client.extension import advertise

from umbod.config import AppConfig
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.core.system_settings import create_system_settings_service_with_defaults
from umbod.core.system_settings.models import UpdatePortableConnectorSettings
from umbod.hosting import review_host
from umbod.review_descriptors import DELETION, PERSONAL_OAUTH, ReviewDescriptor
from umbod.mcp.administrator import setup_app
from umbod.mcp.auth import MCPAuthProviderFactory
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_application import _request_branches, application, application_settings, telemetry as telemetry, transport
from .test_connector_deletion import DELETE, _unexpected_prompt
from .test_deletion_reviews import RECEIPT, _challenge, _resume
from .test_publication import register_downstream


pytestmark = pytest.mark.asyncio
_HOST = "https://host.example/client.json"
_UPSTREAM = "https://shared.example/oidc.json"
_SITE = "https://workspace.example"
_EXTENSION = "tech.umbod/admin-review"
_CAPABILITIES = {"version": 1, "isolatedWorkspaceOrigin": True, "authenticatedSameOriginRest": True}
_DELETE = {"request": DELETE}


@pytest.fixture
def install_browser(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[ReviewDescriptor], None]:
    asset = tmp_path / "browser.html"
    monkeypatch.setattr(review_host, "standalone_asset", Mock(return_value=asset))

    def install(descriptor: ReviewDescriptor) -> None:
        asset.write_text(descriptor.marker, encoding="utf-8")

    return install


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, install_browser: Callable[[ReviewDescriptor], None]) -> AppConfig:
    install_browser(DELETION)
    asset = tmp_path / "index.html"
    asset.write_text(f'{DELETION.marker}<script>const origin="__UMBOD_ADMIN_REVIEW_ORIGIN__"</script>', encoding="utf-8")
    monkeypatch.setattr(setup_app, "SETUP_APP_BUNDLE", asset)
    config = application_settings()
    config.endpoints.site_base_url = _SITE
    config.mcp_administrator.trusted_app_client_ids = (_HOST, _UPSTREAM)
    return config


@pytest.fixture
def proxy(settings: AppConfig, monkeypatch: pytest.MonkeyPatch) -> GoogleProvider:
    settings.mcp.auth_mode = "oidc"
    provider = GoogleProvider(
        client_id=_UPSTREAM, client_secret="testing", client_storage=MemoryStore(), base_url=settings.mcp_administrator.base_url,
    )
    upstream = AccessToken(
        token="upstream", client_id=_UPSTREAM, scopes=["openid"],
        claims={"sub": "admin", "iss": "https://accounts.google.com", "groups": ["administrators"], _EXTENSION: _HOST},
    )
    monkeypatch.setattr(provider._token_validator, "verify_token", AsyncMock(return_value=upstream))
    monkeypatch.setattr(MCPAuthProviderFactory, "create_for_base_url", Mock(return_value=provider))
    return provider


async def _bearer(proxy: GoogleProvider, client_id: str) -> str:
    now = time()
    jti = str(uuid4())
    tokens = UpstreamTokenSet(
        upstream_token_id=jti, access_token="upstream", refresh_token=None, refresh_token_expires_at=None,
        expires_at=now + 3600, token_type="Bearer", scope="openid", client_id=client_id, created_at=now,
    )
    await proxy._upstream_token_store.put(key=jti, value=tokens)
    await proxy._jti_mapping_store.put(key=jti, value=JTIMapping(jti=jti, upstream_token_id=jti, created_at=now))
    return proxy.jwt_issuer.issue_access_token(client_id=client_id, scopes=["openid"], jti=jti)


@pytest.mark.usefixtures("proxy")
async def test_production_worker_requires_a_configured_approval_state_key(
    settings: AppConfig, telemetry: McpTelemetryDependencies,
) -> None:
    settings.admin_authentication.environment = "production"
    with pytest.raises(ValueError, match="approval state key is required"):
        async with application(settings, telemetry):
            pytest.fail("A production worker must not use a process-local key")


async def test_another_proxy_client_for_the_same_administrator_cannot_use_or_consume_the_challenge(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies,
) -> None:
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, await _bearer(proxy, "first")), elicitation_handler=_unexpected_prompt) as first,
        Client(transport(app, await _bearer(proxy, "second")), elicitation_handler=_unexpected_prompt) as second,
    ):
        challenge = await _challenge(first)
        refused = await _resume(second, challenge)
        assert refused.is_error
        accepted = await _resume(first, challenge)
        assert not accepted.is_error
        assert accepted.structured_content["result"]["result"] == RECEIPT
        assert (await _resume(second, challenge)).is_error


async def test_dedicated_workers_can_resume_the_same_sealed_deletion_challenge(
    settings: AppConfig, telemetry: McpTelemetryDependencies, shared_persistence: PersistenceRuntime,
) -> None:
    settings.connector_security.approval_state_key = "shared-administrator-approval-key-for-the-two-workers"
    token = settings.mcp.test_bearer_token
    async with (
        application(settings, telemetry, provision=register_downstream, shared_persistence=shared_persistence) as worker_one,
        application(settings, telemetry, shared_persistence=shared_persistence) as worker_two,
        Client(transport(worker_one, token), elicitation_handler=_unexpected_prompt) as first,
        Client(transport(worker_two, token), elicitation_handler=_unexpected_prompt) as second,
    ):
        challenge = await _challenge(first)
        accepted = await _resume(second, challenge)
        assert not accepted.is_error
        assert accepted.structured_content["result"]["result"] == RECEIPT
        replay = await _resume(first, challenge)
        assert replay.structured_content == accepted.structured_content


@pytest.mark.parametrize(("mode", "portable"), [("legacy", False), ("2026-07-28", False), ("legacy", True)])
async def test_verified_downstream_host_can_review_deletion_independently_of_portable_access(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies, mode: str, portable: bool,
) -> None:
    async def provision(database: Database) -> None:
        await register_downstream(database)
        if portable:
            service = create_system_settings_service_with_defaults(database, defaults=ConfiguredSystemSettingsDefaults(settings))
            await service.set_portable_connectors_enabled("administrator", UpdatePortableConnectorSettings(portable_connectors_enabled=True))

    async with (
        application(settings, telemetry, provision=provision) as app,
        Client(transport(app, await _bearer(proxy, _HOST)), mode=mode, extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES),
        ]) as client,
    ):
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert tools["admin_apply"].meta["ui"]["resourceUri"] == setup_app.SETUP_APP_URI
        assert ("connector_setup_action" in tools) == portable
        operations = {branch["properties"]["operation"]["const"] for branch in _request_branches(tools["admin_apply"].input_schema)}
        assert ("apply_portable_revision" in operations) == portable
        resources = {str(resource.uri): resource for resource in await client.list_resources()}
        assert resources[setup_app.SETUP_APP_URI].title == "Connector review"
        resource, = await client.read_resource(setup_app.SETUP_APP_URI)
        assert resource.text == f'{DELETION.marker}<script>const origin="{_SITE}"</script>'
        result = await client.call_tool("admin_apply", _DELETE)
        handoff = result.structured_content["result"]["result"]
        assert handoff["mechanism"] == "embedded_review" and handoff["resource_uri"] == setup_app.SETUP_APP_URI
        assert "review_url" not in handoff


@pytest.mark.parametrize(("client_id", "mime", "extension"), [
    (_UPSTREAM, UI_MIME_TYPE, _CAPABILITIES),
    ("https://unknown.example/client.json", UI_MIME_TYPE, _CAPABILITIES),
    (_HOST, "text/html", _CAPABILITIES),
    (_HOST, UI_MIME_TYPE, {}),
    (_HOST, UI_MIME_TYPE, {**_CAPABILITIES, "version": True}),
    (_HOST, UI_MIME_TYPE, {**_CAPABILITIES, "isolatedWorkspaceOrigin": 1}),
    (_HOST, UI_MIME_TYPE, {**_CAPABILITIES, "authenticatedSameOriginRest": False}),
])
async def test_unsupported_hosts_only_get_browser_review(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies,
    client_id: str, mime: str, extension: dict[str, object],
) -> None:
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, await _bearer(proxy, client_id)), mode="legacy", extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [mime]}), advertise(_EXTENSION, extension),
        ]) as client,
    ):
        assert setup_app.SETUP_APP_URI not in {str(resource.uri) for resource in await client.list_resources()}
        result = await client.call_tool("admin_apply", _DELETE)
        handoff = result.structured_content["result"]["result"]
        assert handoff["mechanism"] == "browser_review"
        assert handoff["review_url"] == f'{_SITE}/api/admin/connector-deletion-reviews/{handoff["interaction_id"]}/review'


@pytest.mark.parametrize("marker", ["", PERSONAL_OAUTH.marker])
async def test_missing_deletion_marker_requires_browser_even_when_oauth_app_is_available(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies, marker: str,
) -> None:
    setup_app.SETUP_APP_BUNDLE.write_text(f"{marker} __UMBOD_ADMIN_REVIEW_ORIGIN__", encoding="utf-8")
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, await _bearer(proxy, _HOST)), mode="legacy", extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES),
        ]) as client,
    ):
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert ("ui" in (tools["admin_apply"].meta or {})) == bool(marker)
        assert (setup_app.SETUP_APP_URI in {str(resource.uri) for resource in await client.list_resources()}) == bool(marker)
        if marker:
            resource, = await client.read_resource(setup_app.SETUP_APP_URI)
            assert resource.text == f"{marker} {_SITE}"
        result = await client.call_tool("admin_apply", _DELETE)
        assert result.structured_content["result"]["result"]["mechanism"] == "browser_review"


def _enable_personal_review(settings: AppConfig) -> None:
    settings.personal_connections.enabled = True
    settings.personal_connections.identity_namespace = "test:trusted"
    setup_app.SETUP_APP_BUNDLE.write_text(f"{PERSONAL_OAUTH.marker} __UMBOD_ADMIN_REVIEW_ORIGIN__", encoding="utf-8")


def _personal_request(key: str) -> dict[str, object]:
    return {"request": {"operation": "prepare_connector_setup", "proposal": {
        "operation": "create", "connector": {"connector_kind": "downstream_mcp"},
        "idempotency_key": key,
        "configuration": {"authentication": {"auth_type": "oauth", "authorization_mode": "personal"}},
    }}}


async def test_personal_app_review_is_bound_to_downstream_client_without_portable_access(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies, install_browser: Callable[[ReviewDescriptor], None],
) -> None:
    _enable_personal_review(settings)
    install_browser(PERSONAL_OAUTH)
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, await _bearer(proxy, _HOST)), mode="legacy", extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES),
        ]) as host,
        Client(transport(app, await _bearer(proxy, "other"))) as other,
    ):
        resource, = await host.read_resource(setup_app.SETUP_APP_URI)
        assert resource.text == f"{PERSONAL_OAUTH.marker} {_SITE}"
        key = str(uuid4())
        result = await host.call_tool("admin_apply", _personal_request(key))
        handoff = result.structured_content["result"]["result"]
        assert handoff["mechanism"] == "embedded_review"
        status = {"request": {"operation": "read_setup", "setup_id": handoff["setup_id"]}}
        assert (await other.call_tool("admin_inspect", status, raise_on_error=False)).is_error
        pending = await host.call_tool("admin_inspect", status)
        status_only = pending.structured_content["result"]["result"]
        assert status_only["delivery"] == "pending"
        recover = {"request": {"operation": "recover_setup", "idempotency_key": key}}
        restored = await host.call_tool("admin_inspect", recover)
        assert restored.structured_content["result"]["result"] == handoff
        setup_app.SETUP_APP_BUNDLE.write_text(f"{DELETION.marker} __UMBOD_ADMIN_REVIEW_ORIGIN__", encoding="utf-8")
        unavailable = await host.call_tool("admin_inspect", recover)
        assert unavailable.structured_content["result"]["result"] == status_only


async def test_development_bearer_needs_personal_browser_shell_even_with_app_capabilities(
    settings: AppConfig, telemetry: McpTelemetryDependencies, install_browser: Callable[[ReviewDescriptor], None],
) -> None:
    _enable_personal_review(settings)
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, settings.mcp.test_bearer_token), mode="legacy", extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES),
        ]) as client,
    ):
        request = _personal_request(str(uuid4()))
        blocked = await client.call_tool("admin_apply", request, raise_on_error=False)
        assert blocked.is_error
        assert blocked.meta["computerlove.tech/umbod"]["guidance"]["operation_state"] == "not_started"
        install_browser(PERSONAL_OAUTH)
        result = await client.call_tool("admin_apply", request)
        handoff = result.structured_content["result"]["result"]
        assert handoff["mechanism"] == "browser_review"
        assert handoff["review_url"] == f'{_SITE}/api/admin/connector-proposals/{handoff["setup_id"]}/review'


async def test_development_authentication_is_not_host_proof(settings: AppConfig, telemetry: McpTelemetryDependencies) -> None:
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, settings.mcp.test_bearer_token), mode="legacy", extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES),
        ]) as client,
    ):
        result = await client.call_tool("admin_apply", _DELETE)
        assert result.structured_content["result"]["result"]["mechanism"] == "browser_review"
