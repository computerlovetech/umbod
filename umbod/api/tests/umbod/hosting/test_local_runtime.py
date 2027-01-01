import asyncio
import socket
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager, nullcontext
from pathlib import Path
from secrets import token_urlsafe
from threading import Barrier
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp import Client, FastMCP
from fastmcp.client.transports import StreamableHttpTransport
from mcp.shared.exceptions import MCPError
from mcp.types import TextResourceContents
from pytest import MonkeyPatch

from tests.support.local_mcp_oauth import authorize_local_mcp as _authorize_local_mcp
from tests.support.personal_oauth_setup import SuccessfulSetupProvider, install_setup_provider
from tests.umbod.infrastructure.mcp.client.client_fakes import wrap_proxy_client
from umbod.config import AppConfig, defaults
from umbod.mcp import runtime_adapters
from umbod.core.connectors.downstream_mcp.adapters.icon_discovery import FaviconDiscoveringMcpProbe
from umbod.core.connectors.downstream_mcp.endpoint_access import (
    AnonymousInitializationSucceeded, McpEndpointAccessCheck, McpEndpointAccessResult, OAuthNotConfirmed,
)
from umbod.core.connectors.downstream_mcp.probe import DiscoveredCapabilities, DiscoveredCapabilityTool, ProbeCapabilities
from umbod.core.mcp_registry import RegistryEndpoint, RegistryPage, RegistryServer
from umbod.mcp.administrator import composition
from umbod.core.connectors.sdk.managed.tool_names import sdk_public_tool_name
from umbod.core.identity.sdk import managed_id_from_permission_id
from umbod.hosting import create_rest_app
from umbod.hosting.local import runtime as local_runtime
from umbod.hosting.servers import mcp as mcp_server
from umbod.hosting.frontend import mount_frontend
from umbod.hosting.transport.listeners import HttpListener, ListenerStartup
from umbod.hosting.local.runtime import configure_local_runtime, serve_local_runtime
from umbod.hosting.local.sockets import LOOPBACK, LocalBinding, LocalPort, reserve_local_sockets
from umbod.mcp.auth.factory import MCPAuthProviderFactory
from umbod.mcp.filesystem import FILESYSTEM_TOOL_NAMES
from umbod.mcp.filesystem.nodes.links import FILE_RESOURCE_TEMPLATE
from umbod.mcp.sdk_draft_names import SDK_DRAFT_TOOL_NAMES


_FILESYSTEM = "/api/me/filesystem"


def test_local_runtime_ignores_ambient_deployment_settings(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("UMBOD_OTLP_ENABLED=true\n", encoding="utf-8")
    monkeypatch.setenv("UMBOD_PROFILE", "production")
    monkeypatch.setenv("UMBOD_AUTH", "auth0")
    monkeypatch.setenv("UMBOD_ROOT_SECRET", "external-secret")
    monkeypatch.setenv("UMBOD_ADMIN_AUTHENTICATION_SIMULATED_ADMIN", "false")
    monkeypatch.setenv("UMBOD_INSTALLED_CONNECTORS", '{"generation":1,"packages":[]}')
    monkeypatch.setenv("UMBOD_PUBLIC_SITE_ORIGIN", "https://shared.example.com")
    monkeypatch.setenv("UMBOD_FEATURE_MCP_ADMINISTRATOR_ENABLED", "false")
    monkeypatch.setenv("UMBOD_MCP_ADMINISTRATOR_HOSTING", "separate")

    settings = configure_local_runtime(
        tmp_path / "state", ui_port=28000, mcp_port=28001, access_log_enabled=False, log_level="warning",
    )

    assert settings.installed_connectors is None
    assert settings.runtime.auth == "simulation"
    assert settings.admin_authentication.simulated_admin
    assert (tmp_path / "state/root-secret").read_text() != "external-secret"
    assert settings.endpoints.site_base_url == "http://127.0.0.1:28000"
    assert settings.endpoints.mcp_base_url == "http://127.0.0.1:28001"
    assert not settings.otlp_receiver.enabled
    assert not settings.rest.metrics_enabled
    assert not settings.mcp.metrics_enabled
    assert settings.feature_toggles.mcp_administrator_enabled
    assert settings.mcp_administrator.hosting == "shared"


@pytest.mark.parametrize("log_level", ["warning", "info", "error"])
def test_local_runtime_preserves_the_requested_log_level(tmp_path: Path, log_level: str) -> None:
    settings = configure_local_runtime(
        tmp_path, ui_port=28000, mcp_port=28001, access_log_enabled=False, log_level=log_level,
    )

    assert settings.runtime.log_level == log_level


@pytest.mark.asyncio
async def test_packaged_local_rest_profile_matches_verified_mcp_identity(tmp_path: Path) -> None:
    settings = configure_local_runtime(
        tmp_path, ui_port=28000, mcp_port=28001, access_log_enabled=False, log_level="warning",
    )
    app = create_rest_app(settings, admin_verifier=None, oauth_service=None)
    provider = MCPAuthProviderFactory().create(settings)
    assert provider is not None

    with TestClient(app) as client:
        profile = client.get("/api/me/profile")
    token = await provider.verify_token(defaults.MCP_TEST_BEARER_TOKEN)

    assert profile.status_code == 200
    user = profile.json()["user"]
    assert user == {
        "id": "local-test-user",
        "email": "local@umbod.invalid",
        "name": "Local mode",
        "picture": None,
    }
    assert token is not None
    assert token.claims["iss"] == "urn:umbod:local"
    assert {"id": token.claims["sub"], "email": token.claims["email"], "name": token.claims["name"]} == {
        field: user[field] for field in ("id", "email", "name")
    }
    assert settings.personal_connections.identity_namespace == "test:umbod-local"


@pytest.mark.asyncio
async def test_local_mcp_exposes_administrator_tools_on_the_existing_endpoint(
    tmp_path: Path, monkeypatch: MonkeyPatch,
) -> None:
    settings = configure_local_runtime(
        tmp_path, ui_port=28000, mcp_port=28001, access_log_enabled=False, log_level="warning",
    )

    async def serve(
        listeners: tuple[HttpListener, ...], stopping: asyncio.Event, *, listener_startup: ListenerStartup,
    ) -> None:
        listener, = listeners

        def create_http_client(**options: object) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=listener.app), **options)

        transport = StreamableHttpTransport(
            f"{settings.endpoints.mcp_base_url}/mcp",
            headers={"Authorization": f"Bearer {settings.mcp.test_bearer_token}"},
            httpx_client_factory=create_http_client,
        )
        async with listener.app.router.lifespan_context(listener.app), Client(transport) as client:
            tool_names = {tool.name for tool in await client.list_tools()}
            assert {"admin_discover", "admin_inspect", "admin_apply"} <= tool_names
            discovery = await client.call_tool("admin_discover", {"request": {"operation": "list_connectors"}})
            assert not discovery.is_error
        stopping.set()

    monkeypatch.setattr(mcp_server, "serve_configured_listeners", serve)
    await mcp_server.serve_mcp(settings, LOOPBACK, settings.mcp.port, asyncio.Event())


def test_concurrent_local_launchers_read_the_same_private_secret(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    barrier = Barrier(2, timeout=5)
    link = local_runtime.os.link

    def publish(source: str, target: Path) -> None:
        barrier.wait()
        link(source, target)

    def launch() -> AppConfig:
        return configure_local_runtime(tmp_path, 28000, 28001, False, log_level="warning")

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
        patch.setattr(local_runtime.os, "link", publish)
        first, second = pool.submit(launch), pool.submit(launch)
        winner = first.result().connector_security.approval_state_key
        assert winner == second.result().connector_security.approval_state_key
    assert winner == launch().connector_security.approval_state_key
    assert (tmp_path / "root-secret").stat().st_mode & 0o077 == 0


def test_local_runtime_reuses_its_secret_across_restarts(tmp_path: Path) -> None:
    first = configure_local_runtime(
        tmp_path, ui_port=28000, mcp_port=28001, access_log_enabled=False, log_level="warning",
    )
    restarted = configure_local_runtime(
        tmp_path, ui_port=28000, mcp_port=28001, access_log_enabled=False, log_level="warning",
    )

    assert first.filesystem.download_secret == restarted.filesystem.download_secret
    assert first.connector_security.approval_state_key
    assert first.connector_security.approval_state_key == restarted.connector_security.approval_state_key


@asynccontextmanager
async def _running_local_http_runtime(
    tmp_path: Path, monkeypatch: MonkeyPatch, ui_port: int,
) -> AsyncIterator[AppConfig]:
    shutdown_events: list[asyncio.Event] = []

    @contextmanager
    def capture_shutdown_request(shutdown_requested: asyncio.Event) -> Iterator[None]:
        shutdown_events.append(shutdown_requested)
        yield

    monkeypatch.setattr(local_runtime, "capture_shutdown_signals", capture_shutdown_request)
    assets = tmp_path / "assets"
    (assets / "_app").mkdir(parents=True, exist_ok=True)
    (assets / "200.html").write_text("<html></html>", encoding="utf-8")
    data_dir = tmp_path / "state"
    with socket.socket() as occupied:
        occupied.bind((LOOPBACK, 0))
        occupied.listen()
        with reserve_local_sockets(
            LocalPort(ui_port, False), LocalPort(occupied.getsockname()[1], True), LocalBinding.LOOPBACK,
        ) as sockets:
            settings = configure_local_runtime(
                data_dir, sockets.ui_port, sockets.mcp_port, access_log_enabled=False, log_level="warning",
            )

            def mount(app: FastAPI) -> None:
                admin = next(route.app for route in app.routes if getattr(route, "path", "") == "/api/admin")
                install_setup_provider(admin, SuccessfulSetupProvider())
                mount_frontend(
                    app, assets_directory=assets, mcp_origin=settings.endpoints.mcp_base_url,
                    filesystem_preview_max_bytes=settings.filesystem.preview_max_bytes,
                )

            ready = asyncio.Event()
            try:
                async with asyncio.TaskGroup() as test_tasks:
                    ready_task = test_tasks.create_task(ready.wait())
                    serving = test_tasks.create_task(serve_local_runtime(settings, sockets, mount, ready.set))
                    completed, _ = await asyncio.wait(
                        [serving, ready_task], timeout=15, return_when=asyncio.FIRST_COMPLETED,
                    )
                    if serving in completed:
                        await serving
                        pytest.fail("Local runtime exited before the readiness checks")
                    assert ready_task in completed, "Local runtime did not become ready"
                    try:
                        yield settings
                        assert not serving.done(), "Local runtime exited before shutdown was requested"
                    finally:
                        shutdown_requested, = shutdown_events
                        shutdown_requested.set()
                        async with asyncio.timeout(15):
                            await asyncio.shield(serving)
            except ExceptionGroup as failure:
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise asyncio.CancelledError from failure
                raise


async def _upload_from_files(rest: httpx2.AsyncClient, parent_id: str, data: bytes) -> str:
    started = await rest.post(f"{_FILESYSTEM}/nodes/{parent_id}/uploads", json={
        "name": "from-files.txt", "metadata": {"content_type": "text/plain", "attributes": {}},
        "size_bytes": len(data),
    })
    assert started.status_code == 201
    upload = started.json()
    transfer = upload["transfer"]
    staged = await rest.put(transfer["url"], headers=transfer["headers"], content=data)
    assert staged.status_code == 204
    completed = await rest.post(upload["complete_url"])
    assert completed.status_code == 201
    return completed.json()["id"]


async def _set_switch(rest: httpx2.AsyncClient, path: str, revision: str, enabled: bool) -> str:
    response = await rest.patch(path, json={
        "expected_revision": revision,
        "operations": [{"operation": "set", "key": "enabled", "value": enabled}],
    })
    updated = response.raise_for_status().json()
    setting = next(item for item in updated["settings"] if item["key"] == "enabled")
    assert setting["value"] is enabled and setting["source"] == "admin_override"
    return updated["revision"]


_SDK_SETTINGS = "/api/admin/system-settings/sdk-connectors"


async def _disable_sdk_authoring(rest: httpx2.AsyncClient) -> None:
    current = (await rest.get(_SDK_SETTINGS)).raise_for_status().json()
    await _set_switch(rest, _SDK_SETTINGS, current["revision"], False)


async def _check_local_sdk_authoring(mcp: Client, rest: httpx2.AsyncClient) -> None:
    current = (await rest.get(_SDK_SETTINGS)).raise_for_status().json()
    setting = next(item for item in current["settings"] if item["key"] == "enabled")
    assert setting["value"] is True and setting["source"] == "deployment_default"
    assert SDK_DRAFT_TOOL_NAMES <= {tool.name for tool in await mcp.list_tools()}
    drafts = await mcp.call_tool("sdk_connector_list_drafts", {})
    assert drafts.structured_content == {"drafts": [], "next_after_draft_id": None}

    revision = await _set_switch(rest, _SDK_SETTINGS, current["revision"], False)
    assert SDK_DRAFT_TOOL_NAMES.isdisjoint(tool.name for tool in await mcp.list_tools())
    cached = await mcp.call_tool("sdk_connector_list_drafts", {}, raise_on_error=False)
    assert cached.is_error and cached.meta is not None
    assert cached.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == "sdk_drafts_disabled"
    reset = await rest.patch(_SDK_SETTINGS, json={
        "expected_revision": revision,
        "operations": [{"operation": "reset", "key": "enabled"}],
    })
    assert reset.raise_for_status().json() == current
    assert SDK_DRAFT_TOOL_NAMES <= {tool.name for tool in await mcp.list_tools()}


@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("authentication_type", ["none", "bearer"])
async def test_local_agent_can_hand_an_inactive_target_to_the_browser_and_confirm_the_binding(
    tmp_path: Path, monkeypatch: MonkeyPatch, unused_tcp_port: int, authentication_type: str, subtests: pytest.Subtests,
) -> None:
    async with _running_local_http_runtime(tmp_path, monkeypatch, unused_tcp_port) as settings:
        origin = settings.endpoints.site_base_url
        async with httpx2.AsyncClient(base_url=origin, headers={"Origin": origin}) as rest:
            token = await _authorize_local_mcp(rest, settings.endpoints.mcp_base_url)
            transport = StreamableHttpTransport(
                f"{settings.endpoints.mcp_base_url}/mcp", headers={"Authorization": f"Bearer {token}"},
            )
            async with Client(transport) as agent:
                proposal = await _prepare_listings_review(agent, authentication_type)
                setup_id = proposal["setup_id"]
                assert proposal["review_url"] == f"{origin}/setup/{setup_id}"
                page = (await rest.get(proposal["review_url"])).raise_for_status()
                assert page.headers["referrer-policy"] == "strict-origin"
                assert page.headers["cache-control"] == "no-store"
                path = f"/api/admin/connector-proposals/{setup_id}"
                review = (await rest.get(path)).raise_for_status().json()
                assert review["status"] == "waiting_for_user"
                assert review["published"] is False
                (target,) = review["http_targets"]
                assert target["target_id"] == "listings" and target["action"] == "configure"
                assert target["authentication_type"] == authentication_type
                assert target["origin"] == "https://listings.example"
                assert review["configuration"] == {"workspace": "suggested-team", "region": "Europe"}
                fields = {field["name"]: field for field in review["configuration_fields"]}
                assert fields["workspace"]["required"] and fields["workspace"]["min_length"] == 2
                assert fields["region"]["choices"] == ["Europe", "Americas"]
                assert not fields["category"]["required"]
                assert "bearer_token" not in review
                connector = f"/api/admin/connectors/sdk/{review['connector_id']}"
                configuration_url = f"{connector}/configuration"
                initial = (await rest.get(configuration_url)).raise_for_status().json()
                assert initial["http_authentication"]["targets"][0]["authentication"] is None
                approved = {"origin": "https://reviewed.example", "authentication_type": authentication_type}
                authentication = approved.copy()
                if authentication_type == "bearer":
                    authentication["bearer_token"] = token_urlsafe(32)
                body = {"http_targets": {"listings": authentication}}
                values = {"workspace": "corrected-team", "region": "Americas", "category": "Apartments"}
                if authentication_type == "bearer":
                    for invalid in (
                        {"region": "Europe"}, {**values, "region": "unknown"}, {**values, "workspace": "reserved"},
                        {**values, "api_token": "never-echo"}, {**values, "workspace": "x"},
                    ):
                        with subtests.test(configuration=invalid):
                            rejected = await rest.post(f"{path}/approve", json={**body, "configuration": invalid})
                            assert rejected.status_code == 422 and rejected.json() == {"detail": [{"loc": ["body", "configuration"]}]}
                    assert (await rest.get(path)).json() == review
                    assert (await rest.get(configuration_url)).raise_for_status().json() == initial
                saved = (await rest.post(f"{path}/approve", json={**body, "configuration": values})).raise_for_status()
                assert saved.json() == {"status": "ready", "connector_id": review["connector_id"], "published": False}
                assert (await rest.get(path)).raise_for_status().json() == saved.json()
                status = await agent.call_tool("admin_inspect", {
                    "request": {"operation": "read_setup", "setup_id": setup_id},
                })
                assert status.structured_content["result"]["operation"] == "read_setup"
                assert status.structured_content["result"]["result"]["status"] == "ready"
                assert approved["origin"] not in repr(status)
                configuration = (await rest.get(configuration_url)).raise_for_status().json()
                assert configuration["http_authentication"]["targets"][0]["authentication"] == approved
                assert configuration["values"] == values and configuration["configured"]
                assert "corrected-team" not in repr(status)
                runtime = (await rest.get(f"{connector}/runtime")).raise_for_status().json()
                assert runtime["ready"] and runtime["can_publish"] and not runtime["published"]
                assert not any(tool["enabled"] for tool in runtime["tools"])
                if authentication_type == "bearer":
                    secret = authentication["bearer_token"]
                    assert secret not in repr(status)
                    assert all(secret.encode() not in file.read_bytes() for file in (tmp_path / "state").rglob("*") if file.is_file())


async def _admin(agent: Client[Any], tool: str, operation: str, **fields: object) -> Any:
    response = await agent.call_tool(tool, {"request": {"operation": operation, **fields}})
    assert response.structured_content is not None
    assert response.structured_content["result"]["operation"] == operation
    return response.structured_content["result"]["result"]


def _install_downstream_server(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FastMCP("Docs")

    @server.tool(name="list-sections")
    async def list_sections() -> str:
        return "Getting started"

    client_factory = Mock()
    client_factory.create.return_value = wrap_proxy_client(Client(server))
    monkeypatch.setattr(runtime_adapters, "create_downstream_mcp_client_factory", Mock(return_value=client_factory))
    endpoint = "https://docs.example.test/mcp"
    listing = RegistryServer(
        name="test.example/docs", title="Docs", description="Documentation", version="1.0",
        endpoints=(RegistryEndpoint(url=endpoint, required_headers=()),),
    )
    registry = AsyncMock()
    registry.search.return_value = RegistryPage(servers=(listing,), next_cursor="")
    monkeypatch.setattr(composition, "open_official_mcp_registry", Mock(return_value=nullcontext(registry)))
    monkeypatch.setattr(McpEndpointAccessCheck, "check", AsyncMock(return_value=McpEndpointAccessResult(
        anonymous_initialization=AnonymousInitializationSucceeded(), oauth=OAuthNotConfirmed(),
    )))
    probe = AsyncMock(return_value=ProbeCapabilities(endpoint_url=endpoint, capabilities=DiscoveredCapabilities(tools=(
        DiscoveredCapabilityTool(name="list-sections", title="Sections", description="List sections", input_schema={"type": "object"}),
    ))))
    monkeypatch.setattr(FaviconDiscoveringMcpProbe, "probe", probe)
    monkeypatch.setattr(composition, "create_downstream_mcp_probe", Mock(return_value=Mock(probe=probe)))


async def _register_downstream(agent: Client[Any], browser: httpx2.AsyncClient) -> dict[str, str]:
    page = await _admin(agent, "admin_discover", "search_mcp_registry", term="docs")
    endpoint = page["servers"][0]["endpoints"][0]["url"]
    metadata = {"display_name": "Docs", "capability_description": "Documentation", "tool_name_prefix": "docs", "public_path": "/mcp/proxies/docs"}
    setup = await _admin(agent, "admin_apply", "prepare_connector_setup", proposal={
        "operation": "create", "connector": {"connector_kind": "downstream_mcp"}, "idempotency_key": str(uuid4()),
        "configuration": {**metadata, "endpoint_url": endpoint, "authentication": {"auth_type": "none"}},
    })
    review = (await browser.get(f"/api/admin/connector-proposals/{setup['setup_id']}")).raise_for_status().json()
    assert review["authentication"]["auth_type"] == "none" and review["endpoint_url"] == endpoint
    created = (await browser.post("/api/admin/connectors/mcp", headers={"X-Umbod-Setup-Id": setup["setup_id"]}, json={
        "metadata": metadata, "configuration": {"endpoint_url": endpoint, "auth_mode": "none"},
    })).raise_for_status().json()
    connectors = await _admin(agent, "admin_discover", "list_connectors")
    return next(row["connector"] for row in connectors if row["connector"]["connector_id"] == created["connector_id"])


@pytest.mark.asyncio(loop_scope="module")
async def test_registered_shared_server_requires_explicit_activation_grant_and_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unused_tcp_port: int,
) -> None:
    _install_downstream_server(monkeypatch)
    async with _running_local_http_runtime(tmp_path, monkeypatch, unused_tcp_port) as settings:
        origin = settings.endpoints.site_base_url
        async with httpx2.AsyncClient(base_url=origin, headers={"Origin": origin}) as browser:
            token = await _authorize_local_mcp(browser, settings.endpoints.mcp_base_url)
            transport = StreamableHttpTransport(f"{settings.endpoints.mcp_base_url}/mcp", headers={"Authorization": f"Bearer {token}"})
            async with Client(transport) as agent:
                connector = await _register_downstream(agent, browser)
                auth = await _admin(agent, "admin_inspect", "read_connector_authentication_status", connector=connector)
                assert auth["status"] == "not_required"
                probe = await _admin(agent, "admin_inspect", "check_connector_connectivity", connector=connector)
                assert probe["anonymous_initialization"]["kind"] == "anonymous_initialization_succeeded"
                summary = await _admin(agent, "admin_apply", "refresh_connector_discovery", connector=connector)
                assert summary["connector"] == connector and "docs.example.test" not in repr(summary)
                assert summary["tools"] == 1
                health = await _admin(agent, "admin_inspect", "read_connector_authentication_status", connector=connector)
                assert health["health"] == {"status": "healthy", "checked_at": summary["discovered_at"]}
                state = await _admin(agent, "admin_inspect", "read_connector_configuration", connector=connector)
                assert state["can_publish"] and state["publication_state"] == "unpublished"
                capability, = state["capabilities"]
                assert capability["activation_status"] == "disabled"
                target = {"capability_kind": "tool", "capability_key": capability["capability_key"]}
                await _admin(agent, "admin_apply", "update_connector_configuration", connector=connector, desired_state={
                    "operations": [{**target, "operation": "set_capability_activation", "activation_status": "enabled"}],
                })
                await _admin(agent, "admin_apply", "refresh_connector_discovery", connector=connector)
                published = await _admin(agent, "admin_apply", "set_connector_publication", connector=connector, publication_state="published")
                assert published["capabilities"][0]["activation_status"] == "enabled"
                assert "docs_list_sections" not in {tool.name for tool in await agent.list_tools()}
                denied = await agent.call_tool("docs_list_sections", {}, raise_on_error=False)
                assert denied.is_error
                await _admin(agent, "admin_apply", "create_group", group_id="umbod-admins", label="Administrators", description="")
                registered = await _admin(agent, "admin_inspect", "read_group_grants", group_id="umbod-admins")
                await _admin(agent, "admin_apply", "patch_group_grant", group_id="umbod-admins",
                             instance_id=registered["instance_id"], patch={
                                 "operation": "patch_connectors",
                                 "connectors": [{"connector_id": connector["connector_id"], "permission_status": "enabled"}],
                                 "capabilities": [{**target, "connector_id": connector["connector_id"], "permission_status": "enabled"}],
                             })
            async with Client(transport) as agent:
                async with asyncio.timeout(8):
                    while "docs_list_sections" not in {tool.name for tool in await agent.list_tools()}:
                        await asyncio.sleep(0.1)
                result = await agent.call_tool("docs_list_sections", {})
                assert "Getting started" in repr(result.content)


@pytest.mark.asyncio(loop_scope="module")
async def test_local_downstream_handoff_registers_personal_server_without_connecting_an_account(
    tmp_path: Path, monkeypatch: MonkeyPatch, unused_tcp_port: int,
) -> None:
    async with _running_local_http_runtime(tmp_path, monkeypatch, unused_tcp_port) as settings:
        origin = settings.endpoints.site_base_url
        async with httpx2.AsyncClient(base_url=origin, headers={"Origin": origin}) as rest:
            token = await _authorize_local_mcp(rest, settings.endpoints.mcp_base_url)
            transport = StreamableHttpTransport(
                f"{settings.endpoints.mcp_base_url}/mcp", headers={"Authorization": f"Bearer {token}"},
            )
            async with Client(transport) as agent:
                await _disable_sdk_authoring(rest)
                inspection = await agent.call_tool("admin_inspect", {"request": {
                    "operation": "inspect_new", "connector_kind": "downstream_mcp",
                }})
                assert inspection.structured_content["result"]["result"]["prepare_operation"] == "create"
                key = str(uuid4())
                request = {
                    "operation": "create", "connector": {"connector_kind": "downstream_mcp"}, "idempotency_key": key,
                    "configuration": {
                        "endpoint_url": "https://MCP.example/v1/mcp", "display_name": "Listings",
                        "capability_description": "Manage listings", "tool_name_prefix": "homes",
                        "public_path": "/mcp/proxies/real-estate",
                    },
                }
                prepared = await agent.call_tool("admin_apply", {"request": {
                    "operation": "prepare_connector_setup", "proposal": request,
                }})
                assert prepared.structured_content["result"]["operation"] == "prepare_connector_setup"
                proposal = prepared.structured_content["result"]["result"]
                setup_id = proposal["setup_id"]
                assert proposal["review_url"] == f"{origin}/setup/mcp/{setup_id}"
                page = (await rest.get(proposal["review_url"])).raise_for_status()
                assert page.headers["referrer-policy"] == "strict-origin"
                path = f"/api/admin/connector-proposals/{setup_id}"
                review = (await rest.get(path)).raise_for_status()
                assert review.headers["cache-control"] == "no-store"
                assert review.headers["referrer-policy"] == "no-referrer"
                assert review.json()["endpoint_url"] == "https://mcp.example/v1/mcp"
                fields = ("display_name", "capability_description", "tool_name_prefix", "public_path")
                metadata = {field: review.json()[field] for field in fields}
                assert metadata == {field: request["configuration"][field] for field in fields}
                assert (await rest.get(path, headers={"Origin": "https://untrusted.example"})).status_code == 404
                assert (await rest.get(path + "?prefill=external")).status_code == 422
                assert (await rest.post(path + "/cancel", content=b"unexpected")).status_code == 422
                overview = (await rest.post("/api/admin/connectors/mcp/personal-oauth", json={
                    "metadata": metadata,
                    "configuration": {"endpoint_url": "https://corrected.example/mcp"},
                }, headers={"X-Umbod-Setup-Id": setup_id})).raise_for_status().json()
                created = overview["connector"]
                assert created["publication_status"] == "unpublished"
                assert {field: created[field] for field in fields} == metadata
                saved = {
                    "status": "registered", "connector_id": created["connector_id"], "authorization_mode": "personal",
                }
                assert (await rest.get(path)).json() == saved
                assert (await rest.post(path + "/cancel")).json() == saved
                recovered = await agent.call_tool("admin_inspect", {
                    "request": {"operation": "recover_setup", "idempotency_key": key},
                })
                receipt = recovered.structured_content["result"]["result"].copy()
                oauth = receipt.pop("personal_oauth")
                assert receipt == {
                    **saved, "setup_id": setup_id, "expires_at": proposal["expires_at"],
                    "saved_policy_revision": overview["policy"]["revision"],
                }
                assert oauth["observation"] == "current" and oauth["outcome"] == "ready"
                assert oauth["next_action"] == "review_publication"
                assert oauth["setup"]["revision"] == overview["setup"]["revision"]
                assert "corrected.example" not in str(recovered.content)


@pytest.mark.asyncio(loop_scope="module")
async def test_local_sdk_admin_separates_publication_activation_and_grants(
    tmp_path: Path, monkeypatch: MonkeyPatch, unused_tcp_port: int,
) -> None:
    async with _running_local_http_runtime(tmp_path, monkeypatch, unused_tcp_port) as settings:
        origin = settings.endpoints.site_base_url
        async with httpx2.AsyncClient(base_url=origin, headers={"Origin": origin}) as rest:
            token = await _authorize_local_mcp(rest, settings.endpoints.mcp_base_url)
            transport = StreamableHttpTransport(
                f"{settings.endpoints.mcp_base_url}/mcp", headers={"Authorization": f"Bearer {token}"},
            )
            async with Client(transport) as agent:
                proposal = await _prepare_listings_review(agent, "none")
                path = f"/api/admin/connector-proposals/{proposal['setup_id']}"
                review = (await rest.get(path)).raise_for_status().json()
                connector = {"connector_kind": "sdk", "connector_id": f"sdk:{review['connector_id']}"}
                inventory = await agent.call_tool("admin_discover", {"request": {"operation": "list_connectors"}})
                assert {"connector": connector, "display_name": "Listings", "authorization_mode": "shared",
                        "publication_state": "unpublished", "status": "unconfigured", "configured": False,
                        "ready": False, "available_actions": ["configure"]} in inventory.structured_content["result"]["result"]
                inspect = {"request": {"operation": "read_connector_configuration", "connector": connector}}
                publication = {"operation": "set_connector_publication", "connector": connector}
                publish = {"request": {**publication, "publication_state": "published"}}
                activation = {
                    "operation": "set_capability_activation", "capability_kind": "tool",
                    "capability_key": "search", "activation_status": "enabled",
                }
                update = {"operation": "update_connector_configuration", "connector": connector}
                enable = {"request": {**update, "desired_state": {"operations": [activation]}}}
                blocked = (await agent.call_tool("admin_inspect", inspect)).structured_content["result"]["result"]
                assert not blocked["can_publish"] and blocked["publication_state"] == "unpublished"
                for request, code in ((publish, "connector_publication_blocked"), (enable, "sdk_runtime_conflict")):
                    rejected = await agent.call_tool("admin_apply", request, raise_on_error=False)
                    assert rejected.is_error and rejected.meta["computerlove.tech/umbod"]["guidance"]["error"]["code"] == code
                assert (await agent.call_tool("admin_inspect", inspect)).structured_content["result"]["result"] == blocked
                (await rest.post(f"{path}/approve", json={
                    "http_targets": {"listings": {"origin": review["http_targets"][0]["origin"], "authentication_type": "none"}},
                    "configuration": review["configuration"],
                })).raise_for_status()
                await _disable_sdk_authoring(rest)
                await _admin(agent, "admin_apply", "create_group", group_id="umbod-admins", label="Administrators", description="")
                initial = await agent.call_tool("admin_inspect", inspect)
                inspected = initial.structured_content["result"]["result"]
                details = {key: inspected[key] for key in ("setup", "targets", "bindings_ready", "active_revision_id")}
                assert details["setup"] == "not_available" and details["bindings_ready"]
                state = {key: value for key, value in inspected.items() if key not in details}
                assert state["ready"] and state["can_publish"] and state["can_enable"]
                assert state["publication_state"] == "unpublished"
                assert state["capabilities"][0]["activation_status"] == "disabled"
                assert "suggested-team" not in repr(initial) and review["http_targets"][0]["origin"] not in repr(initial)
                group, = state["group_permissions"]
                assert group["group_id"] == "umbod-admins" and group["instance_id"]
                capability, = group["capabilities"]
                assert capability == {"capability_kind": "tool", "capability_key": "search", "status": "disabled"}
                override = {"mode": "direct", "groups": {"umbod-admins": {"mode": "code_mode"}}}

                def exposure(revision: int, mode: str) -> dict[str, object]:
                    return {
                        "operation": "patch_group_grant", "group_id": group["group_id"], "instance_id": group["instance_id"],
                        "patch": {"operation": "patch_connectors", "exposures": [{
                            "connector_id": connector["connector_id"], "expected_revision": revision, "mode": mode,
                        }]},
                    }

                for invalid in (
                    activation, exposure(1, "code_mode"),
                    {**activation, "capability_key": "missing"}, {**activation, "capability_kind": "prompt"},
                ):
                    rejected = await agent.call_tool("admin_apply", {"request": {
                        **update, "desired_state": {"operations": [activation, invalid]},
                    }}, raise_on_error=False)
                    assert rejected.is_error
                assert (await agent.call_tool("admin_inspect", inspect)).structured_content == initial.structured_content
                assert state["exposure"]["revision"] == 0
                exposed = await agent.call_tool("admin_apply", {"request": {
                    **update, "desired_state": {"operations": [exposure(0, "code_mode")]},
                }})
                state = {**state, "exposure": {
                    "revision": 1, "policy": override,
                }}
                assert exposed.structured_content["result"]["result"] == state
                assert (await agent.call_tool("admin_inspect", inspect)).structured_content["result"]["result"] == {**state, **details}
                direct = {"mode": "direct", "groups": {}}
                reset = await agent.call_tool("admin_apply", {"request": {
                    **update, "desired_state": {"operations": [exposure(1, "inherit")]},
                }})
                state = {**state, "exposure": {"revision": 2, "policy": direct}}
                assert reset.structured_content["result"]["result"] == state
                published = (await agent.call_tool("admin_apply", publish)).structured_content["result"]["result"]
                assert published == {**state, "publication_state": "published"}
                assert (await agent.call_tool("admin_inspect", inspect)).structured_content["result"]["result"] == {**published, **details}
                enabled = (await agent.call_tool("admin_apply", enable)).structured_content["result"]["result"]
                assert enabled["capabilities"] == [{**state["capabilities"][0], "activation_status": "enabled"}]
                assert {**enabled, **details} == (await agent.call_tool("admin_inspect", inspect)).structured_content["result"]["result"]
                name = sdk_public_tool_name(UUID(review["connector_id"]), "listings", "search")
                assert name not in {tool.name for tool in await agent.list_tools()}
                await agent.call_tool("admin_apply", {"request": {
                    "operation": "patch_group_grant", "group_id": group["group_id"], "instance_id": group["instance_id"],
                    "patch": {"operation": "patch_connectors", "capabilities": [{
                        "connector_id": connector["connector_id"], "capability_kind": "tool",
                        "capability_key": "search", "permission_status": "enabled",
                    }]},
                }})
            async with Client(transport) as agent:
                async with asyncio.timeout(8):
                    while name not in {tool.name for tool in await agent.list_tools()}:
                        await asyncio.sleep(0.1)
                grants = {"request": {"operation": "read_group_grants", "group_id": group["group_id"]}}
                before = await agent.call_tool("admin_inspect", grants)
                assert before.structured_content["result"]["result"] == {
                    "group_id": group["group_id"], "instance_id": group["instance_id"], "resource_kind": "all",
                    "grants": [{
                        "resource": {
                            "kind": "connector_capability", "connector_id": connector["connector_id"],
                            "capability_kind": "tool", "capability_key": "search",
                        },
                        "action": "use",
                    }],
                }
                assignments = [{**group, "capabilities": [{**capability, "status": "enabled"}]}]
                state = {**state, "group_permissions": assignments}
                enabled = {**enabled, "group_permissions": assignments}
                unpublished = await agent.call_tool("admin_apply", {"request": {**publication, "publication_state": "unpublished"}})
                assert unpublished.structured_content["result"]["result"] == {**enabled, "publication_state": "unpublished"}
                assert (await agent.call_tool("admin_inspect", inspect)).structured_content["result"]["result"] == {**unpublished.structured_content["result"]["result"], **details}
                async with asyncio.timeout(8):
                    while name in {tool.name for tool in await agent.list_tools()}:
                        await asyncio.sleep(0.1)
                disabled = await agent.call_tool("admin_apply", {"request": {
                    **update, "desired_state": {"operations": [{**activation, "activation_status": "disabled"}]},
                }})
                assert disabled.structured_content["result"]["result"] == state
                assert (await agent.call_tool("admin_inspect", grants)).structured_content == before.structured_content


@pytest.mark.asyncio(loop_scope="module")
async def test_local_settings_review_then_combined_update_preserves_omitted_values(
    tmp_path: Path, monkeypatch: MonkeyPatch, unused_tcp_port: int,
) -> None:
    async with _running_local_http_runtime(tmp_path, monkeypatch, unused_tcp_port) as settings:
        origin = settings.endpoints.site_base_url
        async with httpx2.AsyncClient(base_url=origin, headers={"Origin": origin}) as rest:
            token = await _authorize_local_mcp(rest, settings.endpoints.mcp_base_url)
            transport = StreamableHttpTransport(
                f"{settings.endpoints.mcp_base_url}/mcp", headers={"Authorization": f"Bearer {token}"},
            )
            async with Client(transport) as agent:
                await _review_settings_and_targets(agent, rest)


async def _review_settings_and_targets(agent: Client, rest: httpx2.AsyncClient) -> None:
    source = Path(__file__).with_name("fixtures").joinpath("listings.py").read_text(encoding="utf-8").replace(
        '"listings": "Read available listings"', '"listings": "Read available listings", "calendar": "Read dates"',
    )
    created = (await agent.call_tool("sdk_connector_create_draft", {"source": source})).structured_content
    submitted = (await agent.call_tool("sdk_connector_submit_revision", {
        "draft_id": created["draft_id"], "revision_id": created["revision_id"],
    })).structured_content
    connector = {"connector_kind": "sdk", "connector_id": submitted["connector_id"]}
    request = {"operation": "configure", "connector": connector, "expected_revision": submitted["active_revision_id"]}

    async def prepare(configuration: dict[str, object]) -> str:
        result = await agent.call_tool("admin_apply", {"request": {
            "operation": "update_connector_configuration",
            "proposal": {
                **request, "configuration": configuration, "idempotency_key": str(uuid4()),
            },
        }})
        return f"/api/admin/connector-proposals/{result.structured_content['result']['result']['setup_id']}"

    first = await prepare({"settings": {"region": "Europe"}})
    initial = (await rest.get(first)).raise_for_status().json()
    assert initial["http_targets"] == []
    assert initial["configuration"] == {"region": "Europe"}
    values = {"workspace": "from-browser", "region": "Europe"}
    (await rest.post(f"{first}/approve", json={"configuration": values, "http_targets": {}})).raise_for_status()
    targets = {
        name: {"origin": f"https://{name}.example", "authentication_type": "none"}
        for name in ("calendar", "listings")
    }
    combined = await prepare({
        "settings": {"region": "Americas"},
        "http_targets": [{"target_id": name, **metadata} for name, metadata in targets.items()],
    })
    review = (await rest.get(combined)).raise_for_status().json()
    assert review["configuration"] == {**values, "region": "Americas"}
    assert {item["target_id"] for item in review["http_targets"]} == targets.keys()
    saved = await rest.post(f"{combined}/approve", json={"configuration": review["configuration"], "http_targets": targets})
    assert saved.raise_for_status().json()["status"] == "ready"
    replacement = await prepare({"http_targets": [{
        "target_id": "calendar", "action": "replace", "origin": "https://new.example", "authentication_type": "none",
    }]})
    review = (await rest.get(replacement)).raise_for_status().json()
    assert review["http_targets"][0]["action"] == "replace"
    targets["calendar"]["origin"] = "https://new.example"
    (await rest.post(f"{replacement}/approve", json={
        "configuration": {}, "http_targets": {"calendar": targets["calendar"]},
    })).raise_for_status()
    endpoint = f"/api/admin/connectors/sdk/{review['connector_id']}"
    configuration = (await rest.get(f"{endpoint}/configuration")).raise_for_status().json()
    bindings = configuration["http_authentication"]["targets"]
    assert {item["target_id"]: item["authentication"] for item in bindings} == targets
    assert configuration["values"] == {**values, "region": "Americas"}
    inspected = await agent.call_tool("admin_inspect", {"request": {"operation": "read_connector_configuration", "connector": connector}})
    assert "from-browser" not in repr(inspected)
    assert inspected.structured_content["result"]["result"]["setup"]["replaceable_target_ids"] == ["calendar", "listings"]
    (await rest.post(f"{endpoint}/publish")).raise_for_status()
    assert (await rest.get(replacement)).raise_for_status().json()["status"] == "ready"


async def _prepare_listings_review(agent: Client, authentication_type: str) -> dict[str, str]:
    source = Path(__file__).with_name("fixtures").joinpath("listings.py").read_text(encoding="utf-8")
    created = (await agent.call_tool("sdk_connector_create_draft", {"source": source})).structured_content
    submitted = (await agent.call_tool("sdk_connector_submit_revision", {
        "draft_id": created["draft_id"], "revision_id": created["revision_id"],
    })).structured_content
    assert submitted["status"] == "inactive"
    assert managed_id_from_permission_id(submitted["connector_id"]).version == 4
    assert submitted["eligible_target_ids"] == ["listings"]
    prepared = await agent.call_tool("admin_apply", {"request": {
        "operation": "update_connector_configuration",
        "proposal": {
            "operation": "configure", "connector": {"connector_kind": "sdk", "connector_id": submitted["connector_id"]},
            "expected_revision": submitted["active_revision_id"],
            "configuration": {
                "settings": {"workspace": "suggested-team", "region": "Europe"},
                "http_targets": [{"target_id": "listings", "origin": "https://listings.example", "authentication_type": authentication_type}],
            },
            "idempotency_key": str(uuid4()),
        },
    }})
    assert prepared.structured_content["result"]["operation"] == "update_connector_configuration"
    assert prepared.structured_content["result"]["result"]["status"] == "waiting_for_user"
    return prepared.structured_content["result"]["result"]


async def _check_local_diagnostics(mcp: Client, rest: httpx2.AsyncClient) -> list[str]:
    settings = "/api/admin/agent-behaviour"
    defaults = (await rest.get(f"{settings}/defaults")).raise_for_status().json()
    assert defaults["reporting_enabled"] is True
    configuration_url = f"{settings}/configuration"
    configuration = (await rest.get(configuration_url)).raise_for_status().json()
    assert configuration["reporting_enabled"] is True
    assert "report_diagnostic" in {tool.name for tool in await mcp.list_tools()}

    saved = await rest.put(configuration_url, json={
        "expected_revision": configuration["revision"], "reporting_enabled": False,
        "patterns": configuration["patterns"], "playbooks": configuration["playbooks"],
    })
    assert saved.raise_for_status().json()["reporting_enabled"] is False
    assert (await rest.get(configuration_url)).raise_for_status().json()["reporting_enabled"] is False
    names = [tool.name for tool in await mcp.list_tools()]
    assert "report_diagnostic" not in names
    return names


@pytest.mark.asyncio(loop_scope="module")
async def test_local_restart_preserves_disabled_sdk_and_diagnostics(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    path = "/api/admin/agent-behaviour/configuration"
    async with _running_local_http_runtime(tmp_path, monkeypatch, 0) as settings:
        origin = settings.endpoints.site_base_url
        async with httpx2.AsyncClient(base_url=origin, headers={"Origin": origin}) as rest:
            await _disable_sdk_authoring(rest)
            configuration = (await rest.get(path)).raise_for_status().json()
            revision = configuration.pop("revision")
            saved = (await rest.put(path, json={
                **configuration, "reporting_enabled": False, "expected_revision": revision,
            })).raise_for_status().json()

    async with _running_local_http_runtime(tmp_path, monkeypatch, 0) as restarted:
        origin = restarted.endpoints.site_base_url
        async with httpx2.AsyncClient(base_url=origin, headers={"Origin": origin}) as rest:
            assert (await rest.get(path)).raise_for_status().json() == saved
            sdk = (await rest.get(_SDK_SETTINGS)).raise_for_status().json()
            assert sdk["settings"][0]["value"] is False
            token = await _authorize_local_mcp(rest, restarted.endpoints.mcp_base_url)
            transport = StreamableHttpTransport(
                f"{restarted.endpoints.mcp_base_url}/mcp", headers={"Authorization": f"Bearer {token}"},
            )
            async with Client(transport) as client:
                tools = {tool.name for tool in await client.list_tools()}
                assert "admin_discover" in tools
                assert "report_diagnostic" not in tools
                assert SDK_DRAFT_TOOL_NAMES.isdisjoint(tools)


@pytest.mark.asyncio(loop_scope="module")
async def test_packaged_local_mcp_oauth_and_files_rest_share_the_same_private_home(
    tmp_path: Path, monkeypatch: MonkeyPatch, unused_tcp_port: int,
) -> None:
    async with _running_local_http_runtime(tmp_path, monkeypatch, unused_tcp_port) as settings:
        origin = settings.endpoints.site_base_url
        test_transport = StreamableHttpTransport(
            f"{settings.endpoints.mcp_base_url}/mcp",
            headers={"Authorization": f"Bearer {settings.mcp.test_bearer_token}"},
        )
        async with Client(test_transport) as test_bearer:
            names = {tool.name for tool in await test_bearer.list_tools()}
            assert FILESYSTEM_TOOL_NAMES.isdisjoint(names)
            assert SDK_DRAFT_TOOL_NAMES.isdisjoint(names)
            assert (await test_bearer.call_tool("sdk_connector_list_drafts", {}, raise_on_error=False)).is_error
            assert (await test_bearer.call_tool("filesystem_browse", {"operation": "home"}, raise_on_error=False)).is_error
        async with httpx2.AsyncClient(base_url=origin, headers={"Origin": origin}) as rest:
            config = (await rest.get("/app-config.json")).raise_for_status().json()
            assert config["mcpBaseUrl"] == settings.endpoints.mcp_base_url
            assert (await rest.get(f'{config["mcpBaseUrl"]}/system/health')).status_code == 200
            token = await _authorize_local_mcp(rest, settings.endpoints.mcp_base_url)
            transport = StreamableHttpTransport(
                f"{settings.endpoints.mcp_base_url}/mcp", headers={"Authorization": f"Bearer {token}"},
            )
            async with Client(transport) as mcp:
                await _check_local_sdk_authoring(mcp, rest)
                names = await _check_local_diagnostics(mcp, rest)
                discovered = [name for name in names if name in FILESYSTEM_TOOL_NAMES]
                assert sorted(discovered) == sorted(FILESYSTEM_TOOL_NAMES)
                templates = [template.uri_template for template in await mcp.list_resource_templates()]
                assert templates.count(FILE_RESOURCE_TEMPLATE) == 1

                home = await mcp.call_tool("filesystem_browse", {"operation": "home"})
                assert home.structured_content is not None
                home_id = home.structured_content["result"]["node"]["id"]
                uploaded = await mcp.call_tool("filesystem_upload", {
                    "parent_id": home_id, "name": "from-mcp.txt",
                    "metadata": {"content_type": "text/plain", "attributes": {}},
                    "content": {"encoding": "utf-8", "text": "Uploaded by MCP"},
                })
                assert uploaded.structured_content is not None
                file_id = uploaded.structured_content["id"]
                result = await mcp.call_tool("get_filesystem_node", {"node_id": file_id})
                assert result.structured_content is not None
                url = result.structured_content["download"]["url"]
                assert url.startswith(f"{origin}/api/filesystem/downloads/{file_id}/transfer?token=")
                async with httpx2.AsyncClient(follow_redirects=False) as anonymous:
                    attachment = await anonymous.get(url)
                assert attachment.status_code == 200
                assert attachment.content == b"Uploaded by MCP"
                browser_home = (await rest.get(f"{_FILESYSTEM}/browse")).raise_for_status().json()
                assert browser_home["node"]["id"] == home_id
                assert file_id in {entry["id"] for entry in browser_home["entries"]}

                browser_file = await _upload_from_files(rest, home_id, b"Uploaded by Files")
                resource, = await mcp.read_resource(FILE_RESOURCE_TEMPLATE.format(node_id=browser_file))
                assert isinstance(resource, TextResourceContents)
                assert resource.text == "Uploaded by Files"

                settings_path = "/api/admin/system-settings/filesystem"
                switch = "/api/admin/system-settings/filesystem-mcp"
                initial = (await rest.get(switch)).raise_for_status()
                assert next(item["value"] for item in initial.json()["settings"] if item["key"] == "enabled") is True
                assert initial.headers["Cache-Control"] == "no-store"
                approval = (await rest.get(settings_path)).raise_for_status().json()
                revision = initial.json()["revision"]
                assert (await rest.patch(switch, json={
                    "expected_revision": revision,
                    "operations": [{"operation": "set", "key": "enabled", "value": "false"}],
                })).status_code == 422
                disabled_revision = await _set_switch(rest, switch, revision, False)
                assert (await rest.get(settings_path)).raise_for_status().json() == approval
                assert FILESYSTEM_TOOL_NAMES.isdisjoint(tool.name for tool in await mcp.list_tools())
                assert (await mcp.call_tool("filesystem_browse", {"operation": "home"}, raise_on_error=False)).is_error
                with pytest.raises(MCPError, match="Filesystem access denied"):
                    await mcp.read_resource(FILE_RESOURCE_TEMPLATE.format(node_id=browser_file))
                assert (await rest.get(f"{_FILESYSTEM}/browse")).raise_for_status().json()["node"]["id"] == home_id
                await _set_switch(rest, switch, disabled_revision, True)
                assert FILESYSTEM_TOOL_NAMES <= {tool.name for tool in await mcp.list_tools()}
