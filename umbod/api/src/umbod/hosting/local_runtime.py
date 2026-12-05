import asyncio
import os
from collections.abc import Callable
from pathlib import Path
from secrets import token_urlsafe
from tempfile import NamedTemporaryFile

from fastapi import FastAPI
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict
from starlette.applications import Starlette
from starlette.middleware.trustedhost import TrustedHostMiddleware

from umbod.config import AppConfig
from umbod.config.derive import build_app_config
from umbod.config.operator import OperatorSettings
from umbod.hosting.api_server import serve_configured_api, validate_listener_ports
from umbod.hosting.listeners import ListenerStartup, capture_shutdown_signals
from umbod.hosting.local_browser import LocalBrowserOriginMiddleware
from umbod.hosting.local_sockets import LOOPBACK, LocalSockets
from umbod.hosting.mcp_server import serve_configured_mcp


class LocalOperatorSettings(OperatorSettings):
    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


class LocalEnvironmentSettings(BaseSettings):
    """The deployment settings Local mode reads from its environment."""

    model_config = SettingsConfigDict(env_prefix="UMBOD_", extra="ignore", hide_input_in_errors=True)

    filesystem_enabled: bool = True


def _initialize_file(path: Path, content: str) -> None:
    if path.exists():
        return
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete_on_close=False) as pending:
        pending.write(content)
        pending.close()
        try:
            os.link(pending.name, path)
        except FileExistsError:
            pass


def configure_local_runtime(data_dir: Path, ui_port: int, mcp_port: int, access_log_enabled: bool) -> AppConfig:
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    secret_path = data_dir / "root-secret"
    _initialize_file(secret_path, token_urlsafe(48))
    root_secret = secret_path.read_text(encoding="utf-8").strip()
    if not root_secret:
        raise ValueError(f"Local root secret is empty: {secret_path}")
    ui_origin = f"http://{LOOPBACK}:{ui_port}"
    settings = build_app_config(LocalOperatorSettings(
        _env_file=None,
        profile="local",
        auth="dev",
        access_log_enabled=access_log_enabled,
        admin_simulated_admin=True,
        admin_simulated_user_email="local@umbod.invalid",
        admin_simulated_user_name="Local mode",
        root_secret=root_secret,
        data_dir=str(data_dir),
        connector_store="sqlite",
        mcp_messaging_transport="sql",
        public_site_origin=ui_origin,
        public_api_origin=ui_origin,
        internal_api_origin=ui_origin,
        public_mcp_origin=f"http://{LOOPBACK}:{mcp_port}",
        rest_port=ui_port,
        mcp_port=mcp_port,
        feature_mcp_administrator_enabled=True,
        mcp_administrator_hosting="shared",
        filesystem_enabled=LocalEnvironmentSettings().filesystem_enabled,
    ))
    settings.rest.metrics_enabled = False
    settings.mcp.metrics_enabled = False
    validate_listener_ports(settings, ui_port)
    return settings


def prepare_local_connectors(data_dir: Path) -> Path:
    deployment = data_dir / "connectors.json"
    _initialize_file(deployment, '{"connectors":[]}\n')
    return deployment


def _restrict_local_host(app: Starlette) -> None:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[LOOPBACK])


async def serve_local_runtime(
    settings: AppConfig,
    sockets: LocalSockets,
    configure_frontend: Callable[[FastAPI], None],
    on_ready: Callable[[], None],
) -> None:
    def configure_rest(app: FastAPI) -> None:
        app.add_middleware(LocalBrowserOriginMiddleware, site_origin=settings.endpoints.site_base_url)
        _restrict_local_host(app)
        configure_frontend(app)

    shutdown_requested = asyncio.Event()
    ready_services = 0

    def service_ready() -> None:
        nonlocal ready_services
        ready_services += 1
        if ready_services == 2 and not shutdown_requested.is_set():
            on_ready()

    with capture_shutdown_signals(shutdown_requested):
        async with asyncio.TaskGroup() as services:
            services.create_task(serve_configured_api(
                settings, sockets.bind_host, settings.rest.port, shutdown_requested, configure_app=configure_rest,
                listener_startup=ListenerStartup(lambda listener: sockets.workspace, service_ready),
            ))
            services.create_task(serve_configured_mcp(
                settings, sockets.bind_host, settings.mcp.port, shutdown_requested, configure_app=_restrict_local_host,
                listener_startup=ListenerStartup(lambda listener: sockets.mcp, service_ready),
            ))
