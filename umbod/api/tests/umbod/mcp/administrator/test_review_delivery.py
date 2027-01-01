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
from jsonschema import Draft202012Validator
from mcp.client.extension import advertise

from umbod.config import AppConfig
from umbod.config.system_settings import ConfiguredSystemSettingsDefaults
from umbod.core.persistence import Database, PersistenceRuntime
from umbod.core.system_settings import create_system_settings_service_with_defaults
from umbod.core.system_settings.models import UpdateSdkConnectorSettings
from umbod.hosting import review_host
from umbod.review_descriptors import ACTION_REVIEW, DELETION, PERSONAL_OAUTH, ReviewDescriptor
from umbod.mcp.administrator import setup_app
from umbod.mcp.auth import MCPAuthProviderFactory
from umbod.mcp.telemetry import McpTelemetryDependencies

from .test_group_operations import CREATE, DELETE as DELETE_GROUP, GROUP_ID, groups
from .test_publication import register_downstream
from tests.umbod.mcp.administrator.application_support import (
    local_transport,
    request_branches,
    application,
    application_settings,
    telemetry as telemetry,
    transport,
)
from tests.umbod.mcp.administrator.review_support import DELETE, unexpected_prompt, RECEIPT, deletion_challenge, resume_deletion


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
    settings.runtime.profile = "production"
    settings.runtime.auth = "google"
    settings.admin_authentication.mode = "jwt"
    settings.admin_authentication.jwks_url = "https://www.googleapis.com/oauth2/v3/certs"
    settings.oidc.provider = "google"
    settings.oidc.issuer_url = "https://accounts.google.com"
    settings.oidc.audience = _UPSTREAM
    with pytest.raises(ValueError, match="approval state key is required"):
        async with application(settings, telemetry):
            pytest.fail("A production worker must not use a process-local key")


async def test_machine_credentials_can_handoff_but_cannot_consume_native_approval(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies,
    install_browser: Callable[[ReviewDescriptor], None],
) -> None:
    install_browser(ACTION_REVIEW)
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, await _bearer(proxy, "first")), elicitation_handler=unexpected_prompt) as client,
    ):
        challenge = await deletion_challenge(client)
        claims = proxy._token_validator.verify_token.return_value.claims
        claims["idtyp"] = "app"
        assert (await resume_deletion(client, challenge)).is_error
        await client.call_tool("admin_apply", {"request": CREATE})
        result = await client.call_tool("admin_apply", {"request": DELETE_GROUP})
        assert result.structured_content["result"]["result"]["mechanism"] == "browser_review"
        assert await groups(client)
        del claims["idtyp"]
        assert (await resume_deletion(client, challenge)).structured_content["result"]["result"] == RECEIPT


async def test_another_proxy_client_for_the_same_administrator_cannot_use_or_consume_the_challenge(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies,
) -> None:
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(transport(app, await _bearer(proxy, "first")), elicitation_handler=unexpected_prompt) as first,
        Client(transport(app, await _bearer(proxy, "second")), elicitation_handler=unexpected_prompt) as second,
    ):
        challenge = await deletion_challenge(first)
        refused = await resume_deletion(second, challenge)
        assert refused.is_error
        accepted = await resume_deletion(first, challenge)
        assert not accepted.is_error
        assert accepted.structured_content["result"]["result"] == RECEIPT
        assert (await resume_deletion(second, challenge)).is_error


@pytest.mark.parametrize("embedded", [True, False])
async def test_group_handoff_and_inspection_are_bound_to_the_originating_client(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies,
    install_browser: Callable[[ReviewDescriptor], None], embedded: bool,
) -> None:
    install_browser(ACTION_REVIEW)
    setup_app.SETUP_APP_BUNDLE.write_text(f"{ACTION_REVIEW.marker} __UMBOD_ADMIN_REVIEW_ORIGIN__", encoding="utf-8")
    extensions = [advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES)]
    async with (
        application(settings, telemetry) as app,
        Client(transport(app, await _bearer(proxy, _HOST if embedded else "untrusted")), extensions=extensions) as client,
        Client(transport(app, await _bearer(proxy, "other"))) as other,
    ):
        schemas = {tool.name: tool.output_schema for tool in await client.list_tools()}
        await client.call_tool("admin_apply", {"request": CREATE})
        result = await client.call_tool("admin_apply", {"request": DELETE_GROUP})
        Draft202012Validator(schemas["admin_apply"]).validate(result.structured_content)
        envelope = result.structured_content["result"]
        assert envelope["operation"] == "delete_group"
        handoff = envelope["result"]
        identifier = handoff["interaction_id"]
        assert handoff["status"] == "waiting_for_user" and "read_interaction" in repr(result.content)
        if embedded:
            assert handoff["mechanism"] == "embedded_review" and handoff["resource_uri"] == setup_app.SETUP_APP_URI
            assert "review_url" not in handoff
        else:
            assert handoff["mechanism"] == "browser_review" and "resource_uri" not in handoff
            assert handoff["review_url"] == f"{_SITE}/api/admin/action-reviews/{identifier}/review"
        query = {"request": {"operation": "read_interaction", "interaction_id": identifier}}
        forbidden = await other.call_tool("admin_inspect", query, raise_on_error=False)
        assert forbidden.is_error and "Operations" not in repr(forbidden.content)
        pending = await client.call_tool("admin_inspect", query)
        Draft202012Validator(schemas["admin_inspect"]).validate(pending.structured_content)
        review = pending.structured_content["result"]["result"]
        assert review["status"] == "pending" and review["mutation"] == "not_started"
        assert review["target"] == {"group_id": GROUP_ID, "label": "Operations", "revision": 1}
        assert "instance_id" not in repr(pending.content) and await groups(client)


async def test_dedicated_workers_can_resume_the_same_sealed_deletion_challenge(
    settings: AppConfig, telemetry: McpTelemetryDependencies, shared_persistence: PersistenceRuntime,
) -> None:
    settings.connector_security.approval_state_key = "shared-administrator-approval-key-for-the-two-workers"
    token = settings.mcp.test_bearer_token
    async with (
        application(settings, telemetry, provision=register_downstream, shared_persistence=shared_persistence) as worker_one,
        application(settings, telemetry, shared_persistence=shared_persistence) as worker_two,
        Client(transport(worker_one, token), elicitation_handler=unexpected_prompt) as first,
        Client(transport(worker_two, token), elicitation_handler=unexpected_prompt) as second,
    ):
        challenge = await deletion_challenge(first)
        accepted = await resume_deletion(second, challenge)
        assert not accepted.is_error
        assert accepted.structured_content["result"]["result"] == RECEIPT
        replay = await resume_deletion(first, challenge)
        assert replay.structured_content == accepted.structured_content


@pytest.mark.parametrize(("mode", "sdk"), [("legacy", False), ("2026-07-28", False), ("legacy", True)])
async def test_verified_downstream_host_can_review_deletion_independently_of_sdk_access(
    settings: AppConfig, proxy: GoogleProvider, telemetry: McpTelemetryDependencies, mode: str, sdk: bool,
) -> None:
    async def provision(database: Database) -> None:
        await register_downstream(database)
        if sdk:
            service = create_system_settings_service_with_defaults(database, defaults=ConfiguredSystemSettingsDefaults(settings))
            await service.set_sdk_connectors_enabled("administrator", UpdateSdkConnectorSettings(sdk_connectors_enabled=True))

    async with (
        application(settings, telemetry, provision=provision) as app,
        Client(transport(app, await _bearer(proxy, _HOST)), mode=mode, extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES),
        ]) as client,
    ):
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert tools["admin_apply"].meta["ui"]["resourceUri"] == setup_app.SETUP_APP_URI
        assert ("connector_setup_action" in tools) == sdk
        operations = {branch["properties"]["operation"]["const"] for branch in request_branches(tools["admin_apply"].input_schema)}
        assert ("apply_sdk_revision" in operations) == sdk
        resources = {str(resource.uri): resource for resource in await client.list_resources()}
        assert resources[setup_app.SETUP_APP_URI].title == "Administrator review"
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


async def test_personal_app_review_is_bound_to_downstream_client_without_sdk_access(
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


async def test_simulated_oauth_needs_personal_browser_shell_even_with_app_capabilities(
    settings: AppConfig, telemetry: McpTelemetryDependencies, install_browser: Callable[[ReviewDescriptor], None],
) -> None:
    _enable_personal_review(settings)
    async with (
        application(settings, telemetry) as app,
        Client(await local_transport(app, settings), mode="legacy", extensions=[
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


async def test_simulated_authentication_is_not_host_proof(settings: AppConfig, telemetry: McpTelemetryDependencies) -> None:
    async with (
        application(settings, telemetry, provision=register_downstream) as app,
        Client(await local_transport(app, settings), mode="legacy", extensions=[
            advertise(UI_EXTENSION_ID, {"mimeTypes": [UI_MIME_TYPE]}), advertise(_EXTENSION, _CAPABILITIES),
        ]) as client,
    ):
        result = await client.call_tool("admin_apply", _DELETE)
        assert result.structured_content["result"]["result"]["mechanism"] == "browser_review"
