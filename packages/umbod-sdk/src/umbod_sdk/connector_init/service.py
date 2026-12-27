import json
import re
from importlib.metadata import version

from umbod_sdk.connector_checks.checker import validate_project
from umbod_sdk.connector_checks.models import ProjectContents, ProjectSource
from umbod_sdk.connector_init.models import InitPlan, InitRequest
from umbod_sdk.connector_init.port import InitError, ProjectFiles
from umbod_sdk.connector_sources.descriptor import parse_descriptor, validate_directory
from umbod_sdk.connector_sources.project import add_package


def _source(name: str) -> str:
    return f'''from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext

connector = Connector(
    id="{name}",
    name="{name.replace("-", " ").title()}",
    description="Greets a person by name.",
    capability_description="Say hello to a person.",
    configuration={{"type": "object", "properties": {{}}, "additionalProperties": False}},
)


@connector.configuration_check
async def check_configuration(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()


@connector.tool(
    name="say_hello",
    description="Greet a person by name.",
    input_schema={{
        "type": "object",
        "properties": {{"name": {{"type": "string", "description": "Person to greet."}}}},
        "required": ["name"],
        "additionalProperties": False,
    }},
    output_schema={{"type": "string"}},
)
async def say_hello(name: str, *, configuration: dict[str, str], context: HttpContext) -> str:
    return f"Hello, {{name}}!"
'''


def _extend(contents: ProjectContents, directory: str, source: str) -> ProjectContents:
    declarations = [item.declaration.model_dump() for item in contents.sources]
    declarations.append({"directory": directory, "files": ["connector.py"]})
    descriptor = (json.dumps({"version": 1, "connectors": declarations}, indent=2) + "\n").encode()
    declaration = parse_descriptor(descriptor)[-1]
    added = ProjectSource(declaration, {"connector.py": source})
    return ProjectContents(add_package(contents.metadata, directory), descriptor, (*contents.sources, added))


class ConnectorInitializer:
    def __init__(self, files: ProjectFiles) -> None:
        self._files = files

    def plan(self, request: InitRequest) -> InitPlan:
        if len(request.name) > 64 or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", request.name):
            raise InitError("--name must be lowercase words separated by hyphens, at most 64 characters")
        try:
            validate_directory(request.directory)
            original = self._files.inspect(request)
            source = _source(request.name)
            updated = _extend(original.contents, request.directory, source)
            validate_project(updated, version("umbod-sdk"))
        except (ValueError, OSError) as error:
            raise InitError(f"Cannot initialize project: {error}") from error
        return InitPlan(request, original, updated.metadata, updated.descriptor, source)

    def apply(self, plan: InitPlan) -> None:
        if self.plan(plan.request) != plan:
            raise InitError("Project changed since preview; no files were written")
        try:
            self._files.commit(plan)
        except (OSError, ValueError) as error:
            raise InitError(
                f"Initialization failed ({error}); inspect {plan.source_path}, pyproject.toml and "
                "umbod-sources.json for partial changes. No automatic cleanup was attempted."
            ) from error
