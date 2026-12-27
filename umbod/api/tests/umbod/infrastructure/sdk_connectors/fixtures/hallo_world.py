from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


connector = Connector(
    id="hallo_world",
    name="Hallo World",
    description="Returns a greeting.",
    capability_description="Greets the caller.",
    http_targets={},
    configuration={
        "type": "object",
        "properties": {"mode": {"type": "string", "enum": ["ready", "offline"]}},
        "additionalProperties": False,
    },
)


@connector.configuration_check
async def check(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    if configuration.get("mode", "ready") == "ready":
        return ConfigurationCheckResult.valid()
    return ConfigurationCheckResult.invalid(field_messages={"mode": "Choose the active mode."})


@connector.tool(
    name="hallo_world",
    description="Return a greeting.",
    input_schema={"type": "object", "additionalProperties": False},
    output_schema={"type": "string"},
)
async def hallo_world(*, configuration: dict[str, str], context: HttpContext) -> str:
    return "Hallo, world!"
