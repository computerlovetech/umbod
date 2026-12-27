from typing import Any

from umbod_sdk.connectors.api._closed_schema import closed_properties, validate_parameter_name
from umbod_sdk.connectors.api.resource_uris import validate_resource_templates
from umbod_sdk.connectors.api.settings import validate_settings_schema


_V3_FIELDS = {"prompts", "resources", "connection_test"}
_METADATA = {"connector_id", "display_name", "description", "capability_description"}
_REQUIRED = _METADATA | {
    "manifest_version", "configuration_schema", "configuration_check_handler_id", "tools", "prompts", "resources",
}
_READ_FIELD_KEYS = {"type", "title", "description", "minLength", "maxLength", "enum", "const"}
_COMMON = {"description", "handler_id", "input_schema"}
_FIELDS = {
    "tool": _COMMON | {"operation_name"},
    "prompt": _COMMON | {"name"},
    "resource": _COMMON | {"name", "uri_template"},
}


def validate_version_two_fields(manifest: dict[str, Any]) -> None:
    if manifest.keys() & (_V3_FIELDS | {"upload", "uri_template"}) or any(
        tool.keys() & (_V3_FIELDS | {"upload", "uri_template"}) for tool in manifest["tools"]
    ):
        raise ValueError("New SDK capabilities require manifest_version 3")


def validate_version_three_fields(manifest: dict[str, Any], target_fields: frozenset[str]) -> None:
    if _REQUIRED - manifest.keys() or manifest.keys() - _REQUIRED - target_fields - {"connection_test"}:
        raise ValueError("Invalid manifest_version 3 fields")
    for key in _METADATA:
        _nonblank(manifest[key], key)
    if manifest["configuration_check_handler_id"] != "configuration_check":
        raise ValueError("Invalid configuration check handler")
    validate_settings_schema(manifest["configuration_schema"])
    for kind in _FIELDS:
        _validate_records(kind, manifest[kind + "s"])
    if not (manifest["tools"] or manifest["prompts"] or manifest["resources"]):
        raise ValueError("Expected at least one capability")
    validate_resource_templates(manifest["resources"])
    if "connection_test" in manifest:
        _validate_probe(manifest)
    elif not (manifest["prompts"] or manifest["resources"] or any("upload" in tool for tool in manifest["tools"])):
        raise ValueError("Ordinary tools alone require manifest_version 2")


def _nonblank(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected nonblank {field}")
    return value


def _validate_records(kind: str, records: list[dict[str, Any]]) -> None:
    if not isinstance(records, list):
        raise ValueError(f"Expected a list of {kind} records")
    required = _FIELDS[kind]
    allowed = required | {"output_schema", "upload"} if kind == "tool" else required
    names: set[str] = set()
    for record in records:
        if not isinstance(record, dict) or required - record.keys() or record.keys() - allowed:
            raise ValueError(f"Invalid {kind} fields")
        name = _nonblank(record["operation_name" if kind == "tool" else "name"], f"{kind} name")
        _nonblank(record["description"], f"{kind} description")
        if name in names or record["handler_id"] != f"{kind}:{name}":
            raise ValueError(f"Duplicate or invalid {kind} handler")
        names.add(name)
        if "upload" in record:
            validate_upload_schema(record["input_schema"], record["upload"])
        elif kind != "tool":
            _validate_read_schema(record["input_schema"])


def _validate_read_schema(schema: dict[str, Any]) -> None:
    for key, field in closed_properties(schema).items():
        validate_parameter_name(key)
        if field.get("type") != "string" or field.keys() - _READ_FIELD_KEYS:
            raise ValueError("Expected a supported string argument schema")
        if "const" in field and not isinstance(field["const"], str):
            raise ValueError("Expected a string constant")
        choices = field.get("enum", [])
        if not isinstance(choices, list) or not all(isinstance(value, str) for value in choices):
            raise ValueError("Expected string enum values")


def validate_upload_schema(schema: dict[str, Any], upload: str) -> None:
    validate_parameter_name(upload)
    if closed_properties(schema) or "required" in schema:
        raise ValueError("Upload requires the generated empty input schema")


def _validate_probe(manifest: dict[str, Any]) -> None:
    name = _nonblank(manifest["connection_test"], "connection_test")
    operation = manifest.get("http_operations", {}).get(name)
    if (
        not operation
        or operation.keys() != {"target", "method", "path"}
        or operation["method"] != "GET"
        or any("{" in part or "}" in part for part in operation["path"])
    ):
        raise ValueError("connection_test requires a declared fixed GET operation")
