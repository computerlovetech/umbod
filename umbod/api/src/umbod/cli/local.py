import asyncio
import os
from functools import partial
from inspect import Parameter, Signature
from pathlib import Path
from typing import Annotated, Any

import typer

from umbod.config import defaults
from umbod.hosting.listener_sockets import ListenerBindError, format_listener_bind_error
from umbod.hosting.local_sockets import LocalPort, reserve_local_sockets

app = typer.Typer(help="Run Umbod in Local mode without team sign-in.", no_args_is_help=True)

_UMBOD_BANNER = (
    "      |\n"
    "      |\n"
    "     /|\\\n"
    "    / | \\\n"
    "   |  |  |\n"
    "   |     |\n"
    "\n"
    "   Umbod"
)


def run_local_server(data_dir: Path, ui_port: LocalPort, mcp_port: LocalPort, access_log_enabled: bool) -> None:
    from umbod.hosting.frontend import mount_frontend, validate_frontend_assets
    from umbod.hosting.local_runtime import configure_local_runtime, prepare_local_connectors, serve_local_runtime
    from umbod.logging import configure_server_logging

    assets_directory = validate_frontend_assets()
    data_dir = data_dir.expanduser().resolve()
    with reserve_local_sockets(ui_port, mcp_port) as sockets:
        settings = configure_local_runtime(data_dir, sockets.ui_port, sockets.mcp_port, access_log_enabled)
        deployment = prepare_local_connectors(data_dir)
        os.environ["UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH"] = str(deployment)
        configure_server_logging(
            settings.runtime.app_name, settings.runtime.log_level,
            access_log_enabled=settings.runtime.access_log_enabled,
        )
        configure_frontend = partial(
            mount_frontend,
            assets_directory=assets_directory,
            mcp_origin=settings.endpoints.mcp_base_url,
            filesystem_preview_max_bytes=settings.filesystem.preview_max_bytes,
        )

        def announce_ready() -> None:
            typer.echo(f"\n{_UMBOD_BANNER}\n")
            typer.echo(f"Umbod is ready at {settings.endpoints.site_base_url}")
            typer.echo(f"Local MCP endpoint: {settings.endpoints.mcp_base_url}/mcp")

        typer.echo("Starting Umbod in Local mode…")
        asyncio.run(serve_local_runtime(settings, sockets, configure_frontend, announce_ready))


class ServeCommand:
    __name__ = "serve"
    __signature__ = Signature(
        parameters=[
            Parameter(
                "data_dir", Parameter.KEYWORD_ONLY,
                default=Path.home() / ".umbod" / "local",
                annotation=Annotated[Path, typer.Option(help="Directory for local Umbod data.")],
            ),
            Parameter(
                "ui_port", Parameter.KEYWORD_ONLY, default=None,
                annotation=Annotated[int | None, typer.Option(
                    min=1, max=65535,
                    help=f"Fix the workspace and API port (otherwise try {defaults.REST_PORT}, then a free port).",
                )],
            ),
            Parameter(
                "mcp_port", Parameter.KEYWORD_ONLY, default=None,
                annotation=Annotated[int | None, typer.Option(
                    min=1, max=65535,
                    help=f"Fix the MCP port (otherwise try {defaults.MCP_PORT}, then a free port).",
                )],
            ),
            Parameter(
                "access_log", Parameter.KEYWORD_ONLY, default=defaults.ACCESS_LOG_ENABLED,
                annotation=Annotated[bool, typer.Option(
                    "--access-log/--no-access-log", help="Log HTTP requests, including query strings.",
                )],
            ),
        ],
        return_annotation=None,
    )

    def __call__(self, **options: Any) -> None:
        ui_port, mcp_port = options["ui_port"], options["mcp_port"]
        ui_binding = LocalPort(defaults.REST_PORT, True) if ui_port is None else LocalPort(ui_port, False)
        mcp_binding = LocalPort(defaults.MCP_PORT, True) if mcp_port is None else LocalPort(mcp_port, False)
        try:
            run_local_server(options["data_dir"], ui_binding, mcp_binding, options["access_log"])
        except ListenerBindError as error:
            typer.echo(format_listener_bind_error(error), err=True)
            raise typer.Exit(code=1) from None
        except (OSError, ValueError) as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(code=1) from None


app.command("serve", help="Start the local workspace, API, and MCP server.")(ServeCommand())
