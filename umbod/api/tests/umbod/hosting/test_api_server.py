import asyncio
import sys
import threading
from pathlib import Path
from unittest.mock import Mock, call

import httpx2
import pytest

from umbod.config import AppConfig, OtlpReceiverConfig
from umbod.hosting import frontend
from umbod.hosting.servers import api
from umbod.hosting.transport.listeners import HttpListener, ListenerStartup
from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.authentication.verifiers import ProductionJwksJwtVerifier
from umbod.hosting.servers.api import (
    serve_api,
    validate_listener_ports,
)
from umbod.hosting.transport.shutdown import ProcessShutdownDeadline
from umbod.core.telemetry.analytics import (
    TelemetryAnalyticsReader,
    TelemetryAnalyticsRuntime,
    TelemetryAnalyticsWriter,
)


@pytest.mark.asyncio
async def test_startup_failure_signals_shutdown_before_entering_runtime_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopping = asyncio.Event()
    cleanup_started = asyncio.Event()
    cleanup_allowed = asyncio.Event()

    class FailingStartupRuntime:
        async def ensure_ready(self) -> None:
            raise RuntimeError("startup failed")

        async def shutdown(self) -> None:
            assert stopping.is_set()
            cleanup_started.set()
            await cleanup_allowed.wait()

        def create_reader(self) -> TelemetryAnalyticsReader:
            raise AssertionError("Startup failure must not create an analytics reader")

        def create_writer(self) -> TelemetryAnalyticsWriter:
            raise AssertionError("Startup failure must not create an analytics writer")

    runtime = FailingStartupRuntime()

    def create_runtime(settings: AppConfig) -> TelemetryAnalyticsRuntime:
        return runtime

    monkeypatch.setattr(
        "umbod.hosting.servers.api.create_configured_analytics_runtime", create_runtime
    )
    task = asyncio.create_task(serve_api(AppConfig(), "127.0.0.1", 8000, stopping, configure_app=Mock()))
    try:
        await asyncio.wait_for(cleanup_started.wait(), timeout=1)
        assert stopping.is_set()
    finally:
        cleanup_allowed.set()
        with pytest.raises(RuntimeError, match="startup failed"):
            await task


def test_shutdown_deadline_requests_nonzero_exit_when_cleanup_stalls() -> None:
    from umbod.hosting.servers.api import ProcessShutdownDeadline as compatibility_alias

    assert compatibility_alias is ProcessShutdownDeadline
    terminated = threading.Event()
    codes: list[int] = []

    def terminate(code: int) -> None:
        codes.append(code)
        terminated.set()

    deadline = ProcessShutdownDeadline(0.01, terminate)
    deadline.arm()
    deadline.arm()
    try:
        assert terminated.wait(timeout=1)
        assert codes == [1]
    finally:
        deadline.cancel()


def test_completed_shutdown_cancels_process_deadline() -> None:
    terminated = threading.Event()

    def terminate(code: int) -> None:
        terminated.set()

    deadline = ProcessShutdownDeadline(0.02, terminate)
    deadline.arm()
    deadline.cancel()
    assert not terminated.wait(timeout=0.04)


@pytest.mark.asyncio
async def test_shutdown_deadline_exits_even_when_main_thread_is_blocked(
    tmp_path: Path,
) -> None:
    startup_timeout = 30
    shutdown_timeout = 5
    diagnostics = tmp_path / "shutdown-deadline.stderr"
    with diagnostics.open("wb") as output:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            (
                "import os, sys, threading; "
                "from umbod.hosting.transport.shutdown import ProcessShutdownDeadline; "
                "deadline = ProcessShutdownDeadline(0.02, os._exit); "
                "print('ready', flush=True); "
                "assert sys.stdin.readline() == 'shutdown\\n'; "
                "deadline.arm(); threading.Event().wait()"
            ),
            cwd=tmp_path,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=output,
        )
        phase = "startup"
        try:
            try:
                assert process.stdout is not None
                assert process.stdin is not None
                ready = await asyncio.wait_for(process.stdout.readline(), startup_timeout)
                assert ready == b"ready\n", diagnostics.read_text()
                phase = "shutdown"
                process.stdin.write(b"shutdown\n")
                await process.stdin.drain()
                await asyncio.wait_for(process.communicate(), shutdown_timeout)
                assert process.returncode == 1, diagnostics.read_text()
            finally:
                if process.returncode is None:
                    process.kill()
                await process.communicate()
        except TimeoutError as error:
            raise AssertionError(
                f"Timed out during deadline subprocess {phase}: {diagnostics.read_text()}"
            ) from error


@pytest.mark.parametrize(
    "port,message",
    [
        (0, "REST listener port must be between 1 and 65535"),
        (65536, "REST listener port must be between 1 and 65535"),
        (8011, "REST listener port must differ from MCP and metrics ports"),
        (8012, "REST listener port must differ from MCP and metrics ports"),
    ],
)
def test_effective_rest_port_rejects_invalid_or_reserved_values(port: int, message: str) -> None:
    settings = AppConfig()
    with pytest.raises(ValueError, match=message):
        validate_listener_ports(settings, port)


def test_explicit_api_port_cannot_collide_with_enabled_collector() -> None:
    settings = AppConfig(otlp_receiver=OtlpReceiverConfig(enabled=True, port=4318))
    with pytest.raises(ValueError, match="Collector listener port"):
        validate_listener_ports(settings, 4318)


async def _check_workspace_group_creation(client: httpx2.AsyncClient, origin: str) -> None:
    path = "/api/admin/groups"
    headers = {
        "X-Auth-Request-Access-Token": "Bearer trusted",
        "Cookie": "gateway=session",
        "X-Umbod-Web-Request": "1",
    }
    group = {"group_id": "workspace-team"}
    denied = await client.post(path, headers={**headers, "Origin": "https://other.example.org"}, json=group)
    assert denied.status_code == 403
    assert denied.json() == {"detail": "Forbidden"}
    before = await client.get(path, headers=headers)
    assert before.status_code == 200
    assert before.json()["groups"] == []

    created = await client.post(path, headers={**headers, "Origin": origin}, json=group)
    assert created.status_code == 204, created.text
    after = await client.get(path, headers=headers)
    assert after.status_code == 200
    assert [entry["group_id"] for entry in after.json()["groups"]] == [group["group_id"]]


@pytest.mark.parametrize("enabled", [False, True])
def test_configured_frontend_preserves_api_authentication_and_collector_isolation(
    enabled: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    assets = Mock(return_value=tmp_path)
    monkeypatch.setattr(frontend, "validate_frontend_assets", assets)
    monkeypatch.setenv("UMBOD_API_WITH_FRONTEND", "false")
    monkeypatch.setenv("PUBLIC_AUTH0_DOMAIN", "auth.example.org")
    monkeypatch.setenv("PUBLIC_AUTH0_CLIENT_ID", "public-client" if enabled else "")
    monkeypatch.setenv("PUBLIC_LOGOUT_RETURN_URL", "https://app.example.org/signed-out.html")
    if enabled:
        (tmp_path / "200.html").write_text("workspace")
        (tmp_path / "_app").mkdir()
    origin = "https://app.example.org"
    settings = AppConfig.model_validate({
        "runtime": {"profile": "production", "auth": "auth0"},
        "rest": {"metrics_enabled": False},
        "connector_store": {"type": "inmemory"},
        "otlp_receiver": {"enabled": True},
        "endpoints": {
            "site_base_url": origin, "api_base_url": origin, "mcp_base_url": "https://mcp.example.org",
        },
        "filesystem": {"preview_max_bytes": 1234},
        "admin_authentication": {
            "mode": "jwt", "environment": "production", "jwt_header_name": "X-Auth-Request-Access-Token",
            "jwks_url": "https://auth.example.org/jwks",
        },
        "oidc": {"issuer_url": "https://auth.example.org/", "audience": "umbod-api"},
    })
    claims = JwtClaims(claims={
        "iss": "https://auth.example.org/", "sub": "admin-123",
        "email": "admin@example.org", "groups": ["umbod-admins"],
    })
    verify = Mock(return_value=claims)
    monkeypatch.setattr(ProductionJwksJwtVerifier, "verify", verify)

    async def serve(
        listeners: tuple[HttpListener, ...], stopping: asyncio.Event, *, listener_startup: ListenerStartup,
    ) -> None:
        rest, collector = listeners
        async with rest.app.router.lifespan_context(rest.app), httpx2.AsyncClient(
            transport=httpx2.ASGITransport(rest.app), base_url=origin,
        ) as client:
            assert (await client.get("/system/health")).status_code == 200
            assert (await client.get("/metrics")).status_code == 404
            assert (await client.get("/api/me/profile")).status_code == 401
            response = await client.get(
                "/api/me/profile", headers={"X-Auth-Request-Access-Token": "Bearer trusted"},
            )
            assert response.status_code == 200, response.text
            assert response.json()["user"]["id"] == "admin-123"
            assert response.json()["capabilities"]["administration"] is True
            config = await client.get("/app-config.json")
            if enabled:
                await _check_workspace_group_creation(client, origin)
                assert (await client.get("/")).text == "workspace"
                assert config.json() == {
                    "mode": "configured", "apiBaseUrl": "/api", "mcpBaseUrl": "https://mcp.example.org",
                    "filesystemPreviewMaxBytes": 1234,
                    "logout": {
                        "auth0Domain": "auth.example.org", "clientId": "public-client",
                        "returnTo": "https://app.example.org/signed-out.html",
                    },
                }
            else:
                assert (await client.get("/")).status_code == config.status_code == 404
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(collector.app), base_url="http://collector",
        ) as client:
            assert (await client.get("/app-config.json")).status_code == 404
        stopping.set()

    monkeypatch.setattr(api, "serve_configured_listeners", serve)
    api.run_api_server(settings, "127.0.0.1", 8000, reload=False, with_frontend=enabled)
    assert verify.call_args_list == [call("trusted")] * (4 if enabled else 1)
    assert assets.call_count == int(enabled)
