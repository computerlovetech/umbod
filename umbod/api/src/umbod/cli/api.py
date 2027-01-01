from inspect import Parameter, Signature
from typing import Annotated, Any, Optional

import typer

from umbod.config import AppConfig, load_server_app_config
from umbod.config.server_settings import ApiFrontendStartupError
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.hosting.logging.http import configure_http_log_adapters
from umbod.hosting.transport.sockets import ListenerBindError, format_listener_bind_error
from umbod.logging import configure_server_logging

app = typer.Typer(help="REST API server commands.", no_args_is_help=True)


def run_api_server(settings: AppConfig, host: str, port: int, reload: bool, with_frontend: bool) -> None:
    from umbod.hosting.servers.api import run_api_server as delegate

    delegate(settings, host, port, reload, with_frontend=with_frontend)


def validate_listener_ports(settings: AppConfig, port: int) -> None:
    from umbod.hosting.servers.api import validate_listener_ports as delegate

    delegate(settings, port)


class ServeCommand:
    __name__ = "serve"
    __signature__ = Signature(
        parameters=[
            Parameter(
                "host",
                Parameter.POSITIONAL_OR_KEYWORD,
                default="0.0.0.0",
                annotation=Annotated[
                    str,
                    typer.Option(help="Host interface to bind."),
                ],
            ),
            Parameter(
                "port",
                Parameter.POSITIONAL_OR_KEYWORD,
                default=None,
                annotation=Annotated[Optional[int], typer.Option(help="Port to bind.")],
            ),
            Parameter(
                "with_frontend",
                Parameter.POSITIONAL_OR_KEYWORD,
                default=False,
                annotation=Annotated[
                    bool,
                    typer.Option(
                        "--with-frontend",
                        help="Serve the packaged workspace (UMBOD_API_WITH_FRONTEND, default: false).",
                    ),
                ],
            ),
            Parameter(
                "reload",
                Parameter.POSITIONAL_OR_KEYWORD,
                default=False,
                annotation=Annotated[
                    bool,
                    typer.Option(help="Reload when source files change."),
                ],
            ),
        ],
        return_annotation=None,
    )

    def __call__(self, **kwargs: Any) -> None:
        try:
            settings = load_server_app_config(".env")
        except ValueError as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(code=1) from None
        configured_port = (
            settings.rest.port if kwargs["port"] is None else int(kwargs["port"])
        )
        try:
            validate_listener_ports(settings, configured_port)
        except ValueError as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(code=1) from None
        configure_server_logging(
            settings.runtime.app_name, settings.runtime.log_level,
            adapters=configure_http_log_adapters(settings.runtime.log_level),
        )
        try:
            run_api_server(
                settings,
                host=str(kwargs["host"]),
                port=configured_port,
                reload=bool(kwargs["reload"]),
                with_frontend=bool(kwargs.get("with_frontend", False)),
            )
        except (ApiFrontendStartupError, PersistenceStartupError) as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(code=1) from None
        except ListenerBindError as error:
            typer.echo(format_listener_bind_error(error), err=True)
            raise typer.Exit(code=1) from None
        except (OSError, RuntimeError):
            typer.echo("Unable to run Umbod HTTP listeners.", err=True)
            raise typer.Exit(code=1) from None


app.command("serve")(ServeCommand())
