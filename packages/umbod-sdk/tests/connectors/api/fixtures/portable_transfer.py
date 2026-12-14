from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


operations = {
    "download": {
        "target": "api", "method": "GET", "path": ["original"],
        "response_media_type": "application/pdf", "response_headers": ["ETag"],
    },
    "copy": {
        "target": "api", "method": "PUT", "path": ["copy"],
        "request_encoding": "binary", "request_media_type": "application/pdf",
    },
    "submit": {
        "target": "api", "method": "POST", "path": ["submit"],
        "request_encoding": "multipart",
        "file_fields": {"document": "application/pdf", "thumbnail[]": "image/png"},
        "request_schema": {
            "type": "object",
            "properties": {"tag": {"type": "array", "items": {"type": "string"}}},
            "additionalProperties": False,
        },
    },
}

connector = Connector(
    id="documents",
    name="Documents",
    description="Manage documents.",
    capability_description="Copy documents.",
    configuration={"type": "object"},
    http_targets={"api": "Document service."},
    http_operations=operations,
)


@connector.configuration_check
async def check(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()


@connector.tool(name="forward", description="Copy a document.", input_schema={"type": "object"})
async def forward(*, configuration: dict[str, str], context: HttpContext) -> dict[str, object]:
    download = await context.call("download", path={}, query={})
    value = download["body"]["value"]
    copy = await context.call("copy", path={}, query={}, binary_body=value)
    submit = await context.call("submit", path={}, query={}, multipart_body={
        "fields": {"tag": ["a", "b", "blå +%"]},
        "files": {
            "document": {"filename": "a.pdf", "base64": value},
            "thumbnail[]": {"filename": "preview 1.png", "base64": "iVA="},
        },
    })
    return {"download": download, "copy": copy, "submit": submit}
