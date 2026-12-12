from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext

connector = Connector(
    id="greeting",
    name="Greeting",
    description="Format a greeting.",
    capability_description="Greet a user.",
    configuration={
        "type": "object",
        "properties": {"prefix": {"type": "string", "minLength": 1}},
        "required": ["prefix"],
        "additionalProperties": False,
    },
)


@connector.configuration_check
async def check_greeting(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    if configuration["prefix"].strip():
        return ConfigurationCheckResult.valid()
    return ConfigurationCheckResult.invalid(
        message="Check the greeting settings.", field_messages={"prefix": "Enter a greeting prefix."}
    )


@connector.tool(
    name="greet",
    description="Greet a user.",
    input_schema={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Person to greet."},
            "punctuation": {"type": "string", "default": ""},
        },
        "required": ["name"],
        "additionalProperties": False,
    },
    output_schema={"type": "string"},
)
async def greet(name: str, *, configuration: dict[str, str], context: HttpContext, punctuation: str = "") -> str:
    return f"{configuration['prefix']}, {name}{punctuation}"


@connector.tool(name="count", description="Return one.", input_schema={})
async def count(*, configuration: dict[str, str], context: HttpContext) -> int:
    return 1
