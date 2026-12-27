from difflib import unified_diff
from pathlib import Path
from typing import Annotated

import typer

from umbod_sdk.connector_init import InitError, InitRequest, create_initializer


def init(
    name: Annotated[str, typer.Option(help="Lowercase hyphen-separated connector ID.")],
    directory: Annotated[str, typer.Option(help="Connector directory name under src/.")],
    project: Annotated[Path, typer.Option(default_factory=Path, show_default=False, help="Project directory (defaults to current directory).")],
    apply: Annotated[bool, typer.Option("--apply", default_factory=bool, show_default=False, help="Write the previewed changes.")],
) -> None:
    initializer = create_initializer()
    try:
        plan = initializer.plan(InitRequest(str(project), name, directory))
        typer.echo(f"Planned source for {plan.source_path}:\n{plan.source}")
        typer.echo(f"Planned umbod-sources.json:\n{plan.descriptor.decode()}")
        before = plan.original.contents.metadata.decode().splitlines()
        after = plan.metadata.decode().splitlines()
        if before != after:
            typer.echo("Planned pyproject.toml changes:")
            typer.echo("\n".join(unified_diff(before, after, n=0, lineterm="")))
        if apply:
            initializer.apply(plan)
            typer.echo(f"Applied connector initialization to {plan.source_path}.")
        else:
            typer.echo("Preview only; use --apply to write.")
    except InitError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(code=1) from error
    typer.echo("Run umbod-sdk connectors check for static project checks.")
