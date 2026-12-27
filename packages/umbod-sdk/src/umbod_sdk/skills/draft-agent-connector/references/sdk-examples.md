# Complete SDK connectors

Each block is an independent single-file connector. Use the [SDK reference](sdk-connector.md) for declaration rules and [offline tests](sdk-testing.md) to verify behavior. The inventory contract below is fictional; replace it only with a confirmed API contract.

## Offline: format a label

Save as `labels/connector.py` in the source tree. With prefix `SKU` and number `42`, the result is `SKU-42`. The configuration check rejects a whitespace-only prefix without echoing the submitted value.

```python
from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


connector = Connector(
    id="labels",
    name="Labels",
    description="Format inventory labels offline.",
    capability_description="Create a label from a stock number.",
    configuration={
        "type": "object",
        "properties": {"prefix": {"type": "string", "minLength": 1}},
        "required": ["prefix"],
        "additionalProperties": False,
    },
)


@connector.configuration_check
async def check(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    if not configuration["prefix"].strip():
        return ConfigurationCheckResult.invalid(field_messages={"prefix": "Enter a label prefix."})
    return ConfigurationCheckResult.valid()


@connector.tool(
    name="format_label",
    description="Format a stock number as a label without saving it.",
    input_schema={
        "type": "object",
        "properties": {"number": {"type": "integer"}},
        "required": ["number"],
        "additionalProperties": False,
    },
    output_schema={"type": "string"},
)
async def format_label(*, number: int, configuration: dict[str, str], context: HttpContext) -> str:
    return configuration["prefix"].strip() + "-" + str(number)
```

## HTTP: look up a required item

Save as `inventory/connector.py` in the source tree. Only the item name reaches the caller. A projected `missing_item` code maps to a [typed failure](sdk-errors.md). The administrator binds the origin and supplies the token. Neither belongs in the source or test data.

```python
from umbod_sdk.connectors import ConfigurationCheckResult, Connector, ToolFailure
from umbod_sdk.connectors.http import HttpContext


connector = Connector(
    id="inventory",
    name="Inventory",
    description="Read inventory records.",
    capability_description="Look up an item name by its stock number.",
    configuration={"type": "object", "properties": {}, "additionalProperties": False},
    http_targets={"catalog": "Read inventory items."},
    http_operations={
        "fetch_item": {
            "target": "catalog",
            "method": "GET",
            "path": ["items", "{sku}"],
            "headers": {"X-API-Key": {"source": "token", "slot": "catalog_key"}},
            "response_schema": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
                "additionalProperties": False,
            },
            "error_schemas": {
                "404": {
                    "type": "object",
                    "properties": {"code": {"type": "string"}},
                    "required": ["code"],
                    "additionalProperties": False,
                },
            },
        },
    },
)


@connector.configuration_check
async def check(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()


@connector.tool(
    name="item_name",
    description="Find the name of a required inventory item.",
    input_schema={
        "type": "object",
        "properties": {"sku": {"type": "string", "minLength": 1}},
        "required": ["sku"],
        "additionalProperties": False,
    },
    output_schema={"type": "string"},
)
async def item_name(*, sku: str, configuration: dict[str, str], context: HttpContext) -> str | ToolFailure:
    result = await context.call("fetch_item", path={"sku": sku}, query={})
    if "error" in result or result["body"]["kind"] != "json":
        return ToolFailure(code="dependency_unavailable")
    value = result["body"]["value"]
    if result["status"] == 200:
        return value["name"]
    if result["status"] == 404 and value["code"] == "missing_item":
        return ToolFailure(code="not_found")
    return ToolFailure(code="dependency_unavailable")
```
