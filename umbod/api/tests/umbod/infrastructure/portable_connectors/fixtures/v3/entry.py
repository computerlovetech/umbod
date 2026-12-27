from local_greeting import greeting
from umbod_sdk.connectors import ConfigurationCheckResult, Connector, UploadedFile
from umbod_sdk.connectors.http import HttpContext


connector = Connector(
    id="local_greeter",
    name="Local Greeter",
    description="Returns a local greeting.",
    capability_description="Greets the caller.",
    http_targets={},
    configuration={
        "type": "object",
        "properties": {"workspace": {"type": "string"}, "enabled": {"type": "boolean"}},
        "required": ["workspace", "enabled"],
        "additionalProperties": False,
    },
)
empty = {"type": "object", "properties": {}, "additionalProperties": False}
visitor = {
    "type": "object",
    "properties": {"visitor": {"type": "string"}},
    "required": ["visitor"],
    "additionalProperties": False,
}


@connector.configuration_check
async def check(*, configuration: dict[str, object], context: HttpContext) -> ConfigurationCheckResult:
    if configuration["enabled"]:
        return ConfigurationCheckResult.valid()
    return ConfigurationCheckResult.invalid(field_messages={"enabled": "Enable greetings."})


@connector.tool(name="greet", description="Return a local greeting.", input_schema=empty)
async def greet(*, configuration: dict[str, object], context: HttpContext) -> str:
    return greeting(configuration["workspace"])


@connector.prompt(name="greet", description="Greet a visitor.", input_schema=visitor)
async def prompt(*, configuration: dict[str, object], context: HttpContext, visitor: str) -> str:
    return greeting(configuration["workspace"]) + ", " + visitor


@connector.resource("welcome://local/{visitor}", name="greet", description="Visitor details.", input_schema=visitor)
async def resource(*, configuration: dict[str, object], context: HttpContext, visitor: str) -> dict[str, str]:
    return {"visitor": visitor, "message": greeting(configuration["workspace"])}


@connector.tool(name="inspect", description="Inspect a document.", upload="document")
async def inspect_document(*, configuration: dict[str, object], context: HttpContext, document: UploadedFile) -> str:
    return greeting(configuration["workspace"]) + ": " + document.filename + " " + str(len(document.read()))
