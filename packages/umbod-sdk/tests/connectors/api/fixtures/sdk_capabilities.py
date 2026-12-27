from umbod_sdk.connectors import ConfigurationCheckResult, Connector, UploadedFile
from umbod_sdk.connectors.http import HttpContext


empty = {"type": "object", "properties": {}, "additionalProperties": False}

connector = Connector(
    id="library",
    name="Library",
    description="A document library.",
    capability_description="Read documents.",
    configuration=empty,
    http_targets={"catalog": "Search the catalog."},
    http_operations={"ping": {"target": "catalog", "method": "GET", "path": ["status"]}},
    connection_test="ping",
)


@connector.configuration_check
async def check(*, configuration: dict[str, object], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()


@connector.prompt(name="read", description="Read a document.", input_schema=empty)
async def explain(*, configuration: dict[str, object], context: HttpContext) -> str:
    return "Explain the document."


@connector.prompt(name="outline", description="Outline the document.", input_schema=empty)
async def outline(*, configuration: dict[str, object], context: HttpContext) -> str:
    return "Outline the document."


@connector.resource(
    "library://documents/{key}",
    name="read",
    description="Read a document.",
    input_schema={
        "type": "object",
        "properties": {"key": {"type": "string"}},
        "required": ["key"],
        "additionalProperties": False,
    },
)
async def lookup(*, configuration: dict[str, object], context: HttpContext, key: str) -> dict[str, str]:
    return {"document": key}


@connector.tool(name="read", description="Read an uploaded file.", upload="document")
async def read(*, configuration: dict[str, object], context: HttpContext, document: UploadedFile) -> list[object]:
    return [document.filename, document.media_type, document.size, document.read()[0], document.read()[-1]]
