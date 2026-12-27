from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


operations = {
    "submit": {
        "target": "api",
        "method": "POST",
        "path": ["items"],
        "request_encoding": "form",
        "request_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "tag": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    "change": {
        "target": "api",
        "method": "PATCH",
        "path": ["items", "{id}"],
        "headers": {
            "X-API-Key": {"source": "token"},
            "X-Client": {"source": "token", "slot": "client_id"},
            "X-Version": {"type": "string", "const": "1"},
            "X-View": {"type": "string", "enum": ["short", "full"]},
        },
        "response_headers": ["ETag"],
        "error_schemas": {
            "409": {
                "type": "object",
                "properties": {"code": {"type": "string"}},
                "required": ["code"],
                "additionalProperties": False,
            },
        },
        "request_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
            "additionalProperties": False,
        },
    }
}

connector = Connector(
    id="items",
    name="Items",
    description="Manage items.",
    capability_description="  Change item names.  ",
    configuration={"type": "object"},
    http_targets={"api": "  Manage items.  "},
    http_operations=operations,
)


@connector.configuration_check
async def check(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()


@connector.tool(name="submit", description="Submit an item.", input_schema={"type": "object"})
async def submit(*, configuration: dict[str, str], context: HttpContext) -> dict[str, object]:
    return await context.call("submit", path={}, query={}, form_body={"tag": ["a b", "ø+"], "name": ""})


@connector.tool(name="rename", description="Rename an item.", input_schema={"type": "object"})
async def rename(*, configuration: dict[str, str], context: HttpContext) -> dict[str, object]:
    return await context.call("change", path={"id": "123"}, query={}, headers={"x-view": "short"}, json_body={"name": "x"})
