from importlib.metadata import version
from pathlib import Path
from typing import Annotated

import typer

from umbod_sdk.connector_checks import create_checker, create_release_reader
from umbod_sdk.connector_checks.compatibility import ReleaseMetadataError, ReleaseRequest

connectors_app = typer.Typer(help="Check and initialize connector projects.", no_args_is_help=True)


@connectors_app.command("check")
def check(
    project: Annotated[Path, typer.Option(default_factory=Path, show_default=False, help="Connector project directory (defaults to current directory).")],
    target: Annotated[str | None, typer.Option(default_factory=lambda: None, show_default=False, help="Published synchronized image release; reads core and builder registry metadata.")],
    sdk_version: Annotated[str | None, typer.Option(default_factory=lambda: None, show_default=False, help="Offline SDK version check instead of the installed SDK.")],
) -> None:
    if target is not None and sdk_version is not None:
        raise typer.BadParameter("Use --target or --sdk-version, not both")
    try:
        if target is not None:
            candidate = create_release_reader().read(ReleaseRequest(release=target)).version
            provenance = f"published target {target}"
        elif sdk_version is not None:
            candidate = sdk_version
            provenance = "explicit SDK version; image not verified"
        else:
            candidate = version("umbod-sdk")
            provenance = "installed SDK; image not verified"
        directories = create_checker().check(project, candidate)
    except (ValueError, OSError, ReleaseMetadataError) as error:
        typer.echo(f"{project}: project check failed: {error}", err=True)
        raise typer.Exit(code=1) from error
    typer.echo(
        f"Static project structure passed for {', '.join(directories)}. "
        f"Declared dependency accepts SDK {candidate} ({provenance}). "
        "Run umbod connectors validate-sources --project PATH for offline host validation. "
        "Activation and live connectivity were not checked."
    )
