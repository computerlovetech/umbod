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
from umbod.core.persistence import PersistenceRuntime
from umbod.mcp.administrator import setup_app
from umbod.mcp.auth import MCPAuthProviderFactory
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_application import application, application_settings, telemetry as telemetry, transport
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
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AppConfig:
    asset = tmp_path / "index.html"
    asset.write_text('<script>const origin="__UMBOD_ADMIN_REVIEW_ORIGIN__"</script>', encoding="utf-8")
    monkeypatch.setattr(setup_app, "SETUP_APP_BUNDLE", asset)
    monkeypatch.setattr("umbod.hosting.deletion_review.browser_html", lambda: "<main>Review</main>")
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


@pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
async def test_verified_downstream_host_can_review_deletion_without_portable_access(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies, mode: str,
) -> None:
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, await _bearer(proxy, _HOST)), mode=mode, extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES),
        ]) as client,
    ):
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert tools["admin_apply"].meta["ui"]["resourceUri"] == setup_app.SETUP_APP_URI
        assert "connector_setup_action" not in tools
        resources = {str(resource.uri): resource for resource in await client.list_resources()}
        assert resources[setup_app.SETUP_APP_URI].title == "Connector review"
        resource, = await client.read_resource(setup_app.SETUP_APP_URI)
        assert resource.text == f'<script>const origin="{_SITE}"</script>'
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


async def test_portable_only_bundle_is_not_a_deletion_surface(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies,
) -> None:
    setup_app.SETUP_APP_BUNDLE.write_text("<main>Portable</main>", encoding="utf-8")
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, await _bearer(proxy, _HOST)), mode="legacy", extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES),
        ]) as client,
    ):
        result = await client.call_tool("admin_apply", _DELETE)
        assert result.structured_content["result"]["result"]["mechanism"] == "browser_review"


async def test_development_authentication_is_not_host_proof(settings: AppConfig, telemetry: McpTelemetryDependencies) -> None:
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, settings.mcp.test_bearer_token), mode="legacy", extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES),
        ]) as client,
    ):
        result = await client.call_tool("admin_apply", _DELETE)
        assert result.structured_content["result"]["result"]["mechanism"] == "browser_review"
