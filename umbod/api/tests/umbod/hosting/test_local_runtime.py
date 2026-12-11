import asyncio
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from pytest import MonkeyPatch

from umbod.config import defaults
from umbod.hosting import create_rest_app, local_runtime, mcp_server
from umbod.hosting.frontend import mount_frontend
from umbod.hosting.listeners import HttpListener, ListenerStartup
from umbod.hosting.local_runtime import configure_local_runtime, prepare_local_connectors, serve_local_runtime
from umbod.hosting.local_sockets import LOOPBACK, LocalBinding, LocalPort, reserve_local_sockets
from umbod.mcp.auth.factory import MCPAuthProviderFactory


def test_local_runtime_ignores_ambient_deployment_settings(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("UMBOD_OTLP_ENABLED=true\n", encoding="utf-8")
    monkeypatch.setenv("UMBOD_PROFILE", "production")
    monkeypatch.setenv("UMBOD_PUBLIC_SITE_ORIGIN", "https://shared.example.com")
    monkeypatch.setenv("UMBOD_FEATURE_MCP_ADMINISTRATOR_ENABLED", "false")
    monkeypatch.setenv("UMBOD_MCP_ADMINISTRATOR_HOSTING", "separate")

    settings = configure_local_runtime(
        tmp_path / "state", ui_port=28000, mcp_port=28001, access_log_enabled=False, log_level="warning",
    )

    assert settings.runtime.auth == "dev"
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
async def test_packaged_local_rest_profile_matches_verified_mcp_identity(
    tmp_path: Path, monkeypatch: MonkeyPatch,
) -> None:
    settings = configure_local_runtime(
        tmp_path, ui_port=28000, mcp_port=28001, access_log_enabled=False, log_level="warning",
    )
    deployment = prepare_local_connectors(tmp_path)
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))
    app = create_rest_app(settings, connector_registrations=[], admin_verifier=None, oauth_service=None)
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
    deployment = prepare_local_connectors(tmp_path)
    monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(deployment))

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


def test_local_runtime_reuses_its_secret_across_restarts(tmp_path: Path) -> None:
    first = configure_local_runtime(
        tmp_path, ui_port=28000, mcp_port=28001, access_log_enabled=False, log_level="warning",
    )
    restarted = configure_local_runtime(
        tmp_path, ui_port=28000, mcp_port=28001, access_log_enabled=False, log_level="warning",
    )

    assert first.connector_security.approval_state_key
    assert first.connector_security.approval_state_key == restarted.connector_security.approval_state_key


@pytest.mark.asyncio
async def test_local_runtime_is_reachable_at_both_resolved_origins_when_ready(
    tmp_path: Path, monkeypatch: MonkeyPatch, unused_tcp_port: int,
) -> None:
    shutdown_events: list[asyncio.Event] = []

    @contextmanager
    def capture_shutdown_request(shutdown_requested: asyncio.Event) -> Iterator[None]:
        shutdown_events.append(shutdown_requested)
        yield

    monkeypatch.setattr(local_runtime, "capture_shutdown_signals", capture_shutdown_request)
    assets = tmp_path / "assets"
    (assets / "_app").mkdir(parents=True)
    (assets / "200.html").write_text("<html></html>", encoding="utf-8")
    data_dir = tmp_path / "state"
    with socket.socket() as occupied:
        occupied.bind((LOOPBACK, 0))
        occupied.listen()
        with reserve_local_sockets(
            LocalPort(unused_tcp_port, False), LocalPort(occupied.getsockname()[1], True), LocalBinding.LOOPBACK,
        ) as sockets:
            settings = configure_local_runtime(
                data_dir, sockets.ui_port, sockets.mcp_port, access_log_enabled=False, log_level="warning",
            )
            monkeypatch.setenv("UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH", str(prepare_local_connectors(data_dir)))
            mount = partial(
                mount_frontend, assets_directory=assets, mcp_origin=settings.endpoints.mcp_base_url,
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
                    async with httpx2.AsyncClient() as client:
                        config = await client.get(f"{settings.endpoints.site_base_url}/app-config.json")
                        assert config.status_code == 200
                        assert config.json()["mcpBaseUrl"] == f"http://{LOOPBACK}:{sockets.mcp_port}"
                        assert (await client.get(f'{config.json()["mcpBaseUrl"]}/system/health')).status_code == 200
                    assert not serving.done(), "Local runtime exited before shutdown was requested"
                    shutdown_requested, = shutdown_events
                    shutdown_requested.set()
                    async with asyncio.timeout(15):
                        await asyncio.shield(serving)
            except ExceptionGroup as failure:
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise asyncio.CancelledError from failure
                raise
