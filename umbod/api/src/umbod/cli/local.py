import asyncio
import os
from functools import partial
from inspect import Parameter, Signature
from pathlib import Path
from typing import Annotated, Any

import typer

from umbod.config import defaults

app = typer.Typer(help="Run Umbod in Local mode without team sign-in.", no_args_is_help=True)


def run_local_server(data_dir: Path, ui_port: int, mcp_port: int) -> None:
    from umbod.hosting.frontend import mount_frontend, validate_frontend_assets
    from umbod.hosting.local_runtime import configure_local_runtime, prepare_local_connectors, serve_local_runtime
    from umbod.logging import configure_logging

    assets_directory = validate_frontend_assets()
    data_dir = data_dir.expanduser().resolve()
    settings = configure_local_runtime(data_dir, ui_port, mcp_port)
    deployment = prepare_local_connectors(data_dir)
    os.environ["UMBOD_CONNECTOR_DEPLOYMENT_CONFIGURATION_PATH"] = str(deployment)
    configure_logging(settings.runtime.app_name, settings.runtime.log_level)
    configure_frontend = partial(
        mount_frontend,
        assets_directory=assets_directory,
        mcp_origin=settings.endpoints.mcp_base_url,
        filesystem_preview_max_bytes=settings.filesystem.preview_max_bytes,
    )
    typer.echo(f"Starting Umbod in Local mode at {settings.endpoints.site_base_url}")
    typer.echo(f"Local MCP endpoint: {settings.endpoints.mcp_base_url}/mcp")
    asyncio.run(serve_local_runtime(settings, configure_frontend))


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
                "ui_port", Parameter.KEYWORD_ONLY, default=defaults.REST_PORT,
                annotation=Annotated[int, typer.Option(help="Loopback port for the workspace and API.")],
            ),
            Parameter(
                "mcp_port", Parameter.KEYWORD_ONLY, default=defaults.MCP_PORT,
                annotation=Annotated[int, typer.Option(help="Loopback port for the MCP server.")],
            ),
        ],
        return_annotation=None,
    )

    def __call__(self, **options: Any) -> None:
        try:
            run_local_server(options["data_dir"], options["ui_port"], options["mcp_port"])
        except (OSError, ValueError) as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(code=1) from None


app.command("serve", help="Start the local workspace, API, and MCP server.")(ServeCommand())
