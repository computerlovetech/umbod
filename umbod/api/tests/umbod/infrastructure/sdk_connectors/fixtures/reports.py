from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext


connector = Connector(
    id="reports",
    name="Reports",
    description="Archive billing reports.",
    capability_description="Archive a billing report in the records service.",
    configuration={"type": "object", "properties": {}, "additionalProperties": False},
    http_targets={"billing": "Billing service", "records": "Records service"},
    http_operations={
        "fetch": {
            "target": "billing", "method": "GET", "path": ["report"],
            "response_media_type": "application/pdf",
        },
        "archive": {
            "target": "records", "method": "PUT", "path": ["archive"],
            "request_encoding": "binary", "request_media_type": "application/pdf",
        },
        "attach": {
            "target": "records", "method": "POST", "path": ["attachments"],
            "request_encoding": "multipart", "file_fields": {"report": "application/pdf"},
        },
    },
)


@connector.configuration_check
async def check(*, configuration: dict[str, str], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()


@connector.tool(name="archive_report", description="Archive a billing report.", input_schema={
    "type": "object", "properties": {"attachment": {"type": "boolean"}}, "required": ["attachment"],
})
async def archive_report(*, attachment: bool, configuration: dict[str, str], context: HttpContext) -> dict[str, object]:
    result = await context.call("fetch", path={}, query={})
    if result.get("status") != 200:
        return result
    content = result["body"]["value"]
    if attachment:
        return await context.call("attach", path={}, query={}, multipart_body={
            "fields": {}, "files": {"report": {"filename": "report.pdf", "base64": content}},
        })
    return await context.call("archive", path={}, query={}, binary_body=content)
