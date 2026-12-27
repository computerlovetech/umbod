from local_greeting import greeting
from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


connector = Connector(
    id="local_greeter",
    name="Local Greeter",
    description="Returns a local greeting.",
    capability_description="Greets the caller.",
    http_targets={},
    configuration={"type": "object", "properties": {}, "additionalProperties": False},
)


@connector.configuration_check
async def check(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    if greeting():
        return ConfigurationCheckResult.valid()
    return ConfigurationCheckResult.invalid(message="Missing greeting.")


@connector.tool(
    name="greet",
    description="Return a local greeting.",
    input_schema={"type": "object", "additionalProperties": False},
    output_schema={"type": "string"},
)
async def greet(*, configuration: dict[str, str], context: HttpContext) -> str:
    return greeting()
