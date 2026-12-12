from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


connector = Connector(
    id="greeting",
    name="Greeting",
    description="Compose a greeting.",
    capability_description="This connector greets people by name.",
    http_targets={},
    configuration={"type": "object", "properties": {"prefix": {"type": "string"}}, "required": ["prefix"]},
)


@connector.configuration_check
async def check(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    if configuration["prefix"]:
        return ConfigurationCheckResult.valid()
    return ConfigurationCheckResult.invalid(field_messages={"prefix": "Enter a greeting prefix."})


@connector.tool(
    name="greet", description="Greet by name.",
    input_schema={"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
    output_schema={"type": "string"},
)
async def greet(*, configuration: dict[str, str], context: HttpContext, name: str) -> str:
    return configuration["prefix"] + ", " + name
