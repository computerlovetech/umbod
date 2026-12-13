from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


connector = Connector(
    id="listings",
    name="Listings",
    description="Find available listings.",
    capability_description="Read available listings.",
    configuration={
        "type": "object",
        "properties": {
            "workspace": {"type": "string", "title": "Workspace", "minLength": 2, "maxLength": 40},
            "region": {"type": "string", "title": "Region", "enum": ["Europe", "Americas"]},
            "category": {"type": "string", "title": "Category", "minLength": 1},
        },
        "required": ["workspace", "region"],
        "additionalProperties": False,
    },
    http_targets={"listings": "Read available listings"},
)


@connector.configuration_check
async def check(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    if configuration["workspace"] == "reserved":
        return ConfigurationCheckResult.invalid()
    return ConfigurationCheckResult.valid()


@connector.tool(name="search", description="Find listings.", input_schema={"type": "object"})
async def search(*, configuration: dict[str, str], context: HttpContext) -> dict[str, object]:
    return await context.request(
        "listings", path=["listings"], query=[],
        response_schema={"type": "array", "items": {"type": "string"}},
    )
