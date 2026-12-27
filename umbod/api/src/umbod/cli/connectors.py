import asyncio
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated, NoReturn

import typer

from umbod.core.connectors.sdk.draft_validation import DraftValidationUnavailable
from umbod.core.connectors.sdk.draft_validation.models import ValidatedSource
from umbod.core.connectors.sdk.installed.models import InstalledKey
from umbod.core.connectors.sdk.installed.service import delivery_failures
from umbod.core.connectors.sdk.source import ConnectorSource, InvalidConnectorSource, source_digest
from umbod.infrastructure import open_sdk_draft_validator, read_installed_sources, read_project_sources

app = typer.Typer(help="Offline connector source validation.", no_args_is_help=True)
SDK_DISTRIBUTION = "umbod-sdk"


@app.command("validate-sources", help="Validate declared SDK connector sources offline without installing or activating them.")
def validate_sources(
    dist_info: Annotated[list[Path], typer.Option(default_factory=list, help="Unpacked distribution metadata directory.")],
    project: Annotated[list[Path], typer.Option(default_factory=list, help="Hatchling source project directory.")],
) -> None:
    if len(dist_info) + len(project) != 1:
        _fail("Provide exactly one --project or --dist-info path.")
    scope = "project" if project else "installed"
    try:
        sdk_version = version(SDK_DISTRIBUTION)
        items = read_project_sources(project[0]) if project else read_installed_sources(dist_info[0])
        typer.echo(
            f"Offline Monty validation: scope={scope} Python={sys.version.split()[0]} SDK={sdk_version}. "
            "No activation, credentials or live connectivity verified."
        )
        valid = asyncio.run(_validate_sources({InstalledKey(scope, item.directory): item.source for item in items}))
    except PackageNotFoundError:
        _fail("Installed SDK version unavailable.")
    except InvalidConnectorSource:
        _fail(f"Invalid {scope} connector sources.")
    except DraftValidationUnavailable:
        _fail("Offline validator unavailable.")
    if not valid:
        raise typer.Exit(code=1)


async def _validate_sources(sources: dict[InstalledKey, ConnectorSource]) -> bool:
    async with open_sdk_draft_validator(max_processes=1, deadline_seconds=8.0) as validator:
        outcomes = {key: await validator.validate(source) for key, source in sources.items()}
        failures = delivery_failures({
            key: result.manifest for key, result in outcomes.items()
            if isinstance(result, ValidatedSource) and result.status == "valid"
        })
        valid = True
        for key, outcome in outcomes.items():
            manifest = str(outcome.manifest.manifest_version) if isinstance(outcome, ValidatedSource) else "unknown"
            codes = [diagnostic.code for diagnostic in outcome.diagnostics]
            status = outcome.status
            if key in failures:
                status = "invalid"
                codes.append("duplicate_connector_id" if failures[key].code == "duplicate" else "unsupported_manifest")
            if status != "valid" or not isinstance(outcome, ValidatedSource):
                valid = False
            typer.echo(
                f"{key.directory} sha256={source_digest(sources[key]).hex()} profile={validator.profile_id} "
                f"manifest_version={manifest} outcome={status} diagnostics={','.join(codes) or 'none'}"
            )
    return valid


def _fail(message: str) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(code=1)
