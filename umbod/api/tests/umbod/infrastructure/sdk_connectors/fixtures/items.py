from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


connector = Connector(
    id="items",
    name="Items",
    description="Manage items.",
    capability_description="Change the name of an existing item.",
    configuration={"type": "object", "properties": {}, "additionalProperties": False},
    http_targets={"api": "Manage items"},
    http_operations={
        "change": {
            "target": "api",
            "method": "PATCH",
            "headers": {
                "X-API-Key": {"source": "token", "slot": "key"},
                "X-API-Secret": {"source": "token", "slot": "secret"},
                "X-Version": {"type": "string", "const": "v2"},
            },
            "path": ["items", "{id}"],
            "request_schema": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
                "additionalProperties": False,
            },
            "response_headers": ["ETag"],
            "error_schemas": {
                "409": {
                    "type": "object",
                    "properties": {"code": {"type": "string", "enum": ["stale_revision"]}},
                    "required": ["code"],
                    "additionalProperties": False,
                },
            },
            "response_schema": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "additionalProperties": False,
            },
        },
    },
)


@connector.configuration_check
async def check(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    result = await context.call("change", path={"id": "123"}, query={}, json_body={"name": "x"})
    if result == {"error": "invocation_closed"}:
        return ConfigurationCheckResult.valid()
    return ConfigurationCheckResult.invalid(message="Unexpected HTTP access.")


@connector.tool(name="rename", description="Rename an item.", input_schema={"type": "object"})
async def rename(*, configuration: dict[str, str], context: HttpContext) -> dict[str, object]:
    return await context.call("change", path={"id": "123"}, query={}, json_body={"name": "x"})
