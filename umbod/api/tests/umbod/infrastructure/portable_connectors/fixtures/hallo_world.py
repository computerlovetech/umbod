from umbod_sdk.connectors import Connector


connector = Connector(
    id="hallo_world",
    name="Hallo World",
    description="Returns a greeting.",
    capability_description="Greets the caller.",
    configuration={
        "type": "object",
        "properties": {"mode": {"type": "string", "enum": ["ready", "offline"]}},
        "additionalProperties": False,
    },
)


@connector.configuration_check
def check(*, configuration: dict[str, str]) -> bool:
    return configuration.get("mode", "ready") == "ready"


@connector.tool(
    name="hallo_world",
    description="Return a greeting.",
    input_schema={"type": "object", "additionalProperties": False},
    output_schema={"type": "string"},
)
def hallo_world(*, configuration: dict[str, str]) -> str:
    return "Hallo, world!"
