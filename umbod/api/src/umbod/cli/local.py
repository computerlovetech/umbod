import asyncio
from enum import StrEnum
from functools import partial
from inspect import Parameter, Signature
from pathlib import Path
from typing import Annotated, Any

import typer

from umbod.cli.local_boot import LocalAddresses, terminal_boot_screen
from umbod.config import defaults
from umbod.hosting.transport.sockets import ListenerBindError, format_listener_bind_error
from umbod.hosting.local.sockets import LocalBinding, LocalPort, reserve_local_sockets

app = typer.Typer(help="Run Umbod in Local mode without team sign-in.", no_args_is_help=True)


class _LogLevel(StrEnum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = defaults.LOCAL_LOG_LEVEL
    ERROR = "error"
    CRITICAL = "critical"


def run_local_server(
    data_dir: Path, ui_port: LocalPort, mcp_port: LocalPort, access_log_enabled: bool, binding: LocalBinding,
    *, log_level: str, installed_connectors: list[Path],
) -> None:
    from umbod.hosting.frontend import mount_frontend, validate_frontend_assets
    from umbod.hosting.local.runtime import configure_local_runtime, serve_local_runtime
    from umbod.logging import configure_local_server_logging
    from umbod.hosting.logging.mcp import configure_mcp_logging

    if len(installed_connectors) > 1:
        raise typer.BadParameter("Provide --installed-connectors only once.")
    assets_directory = validate_frontend_assets()
    data_dir = data_dir.expanduser().resolve()
    with reserve_local_sockets(ui_port, mcp_port, binding) as sockets:
        settings = configure_local_runtime(
            data_dir, sockets.ui_port, sockets.mcp_port, access_log_enabled, log_level=log_level,
        )
        if installed_connectors:
            with installed_connectors[0].expanduser().open("rb") as selection:
                settings.installed_connectors = selection.read(64 * 1024 + 1).decode("utf-8", errors="surrogateescape")
        configure_mcp_logging(settings.runtime.app_name, settings.runtime.log_level, configure_local_server_logging)
        configure_frontend = partial(
            mount_frontend,
            assets_directory=assets_directory,
            mcp_origin=settings.endpoints.mcp_base_url,
            filesystem_preview_max_bytes=settings.filesystem.preview_max_bytes,
        )

        screen = terminal_boot_screen(container=binding is LocalBinding.CONTAINER)
        addresses = LocalAddresses(
            workspace=settings.endpoints.site_base_url,
            api_origin=settings.endpoints.api_base_url,
            mcp_origin=settings.endpoints.mcp_base_url,
        )
        screen.starting()
        asyncio.run(serve_local_runtime(settings, sockets, configure_frontend, partial(screen.ready, addresses)))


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
                "installed_connectors", Parameter.KEYWORD_ONLY,
                annotation=Annotated[list[Path], typer.Option(
                    default_factory=list, metavar="PATH", help="JSON file selecting installed connector sources.",
                )],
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
                "container", Parameter.KEYWORD_ONLY, default=False,
                annotation=Annotated[bool, typer.Option(
                    "--container", help="Listen on container interfaces. Publish matching ports on host loopback only.",
                )],
            ),
            Parameter(
                "log_level", Parameter.KEYWORD_ONLY, default=_LogLevel.WARNING,
                annotation=Annotated[_LogLevel, typer.Option(help="Minimum severity for Local mode logs.")],
            ),
            Parameter(
                "access_log", Parameter.KEYWORD_ONLY, default=defaults.ACCESS_LOG_ENABLED,
                annotation=Annotated[bool, typer.Option(
                    "--access-log/--no-access-log", help="Log HTTP requests at INFO. Use --log-level info or debug.",
                )],
            ),
        ],
        return_annotation=None,
    )

    def __call__(self, **options: Any) -> None:
        binding = LocalBinding.CONTAINER if options["container"] else LocalBinding.LOOPBACK
        ui_port, mcp_port = (
            LocalPort(port, False) if port is not None else LocalPort(preferred, binding is LocalBinding.LOOPBACK)
            for port, preferred in ((options["ui_port"], defaults.REST_PORT), (options["mcp_port"], defaults.MCP_PORT))
        )
        try:
            run_local_server(
                options["data_dir"], ui_port, mcp_port, options["access_log"], binding,
                log_level=options["log_level"].value, installed_connectors=options["installed_connectors"],
            )
        except ListenerBindError as error:
            typer.echo(format_listener_bind_error(error), err=True)
            raise typer.Exit(code=1) from None
        except (OSError, ValueError) as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(code=1) from None


app.command("serve", help="Start the local workspace, API, and MCP server.")(ServeCommand())
