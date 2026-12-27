from collections.abc import Mapping
from hashlib import sha256
from json import dumps
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for
from pydantic import JsonValue, TypeAdapter
from referencing import Registry
from referencing.exceptions import Unresolvable
from umbod_sdk.connectors.api import manifest as sdk_manifest

from .contracts import SdkManifest, SdkTool
from .input_budget import MAX_DOCUMENT_BYTES, within_input_budget
from .ports import SdkExecutionError

_MANIFEST = TypeAdapter(SdkManifest)
_JSON_VALUE = TypeAdapter(JsonValue)
_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])


def read_manifest(raw: object) -> SdkManifest:
    try:
        if not isinstance(raw, dict) or type(raw.get("manifest_version")) is not int:
            raise ValueError
        json_snapshot(raw)
        return _project_manifest(sdk_manifest.validate_manifest_schemas(raw))
    except (TypeError, ValueError, SchemaError, RecursionError):
        raise SdkExecutionError("Invalid SDK connector manifest") from None


def _project_manifest(raw: dict[str, Any]) -> SdkManifest:
    manifest = _MANIFEST.validate_python(raw, strict=True)
    registered = sdk_manifest.MANIFEST_TARGETS.fields
    for field in raw:
        if not isinstance(field, str):
            raise ValueError
        if field.endswith(("_targets", "_operations")) and field not in registered:
            raise ValueError
    if registered.intersection(raw) - manifest.keys():
        raise ValueError
    return manifest


def check_manifest_handlers(manifest: SdkManifest) -> None:
    if manifest["configuration_check_handler_id"] != "configuration_check" or not (
        manifest["tools"] or manifest.get("prompts") or manifest.get("resources")
    ):
        raise SdkExecutionError("Invalid SDK connector handlers")
    operations: set[str] = set()
    for tool in manifest["tools"]:
        name = tool["operation_name"]
        if not name.strip() or name in operations or tool["handler_id"] != f"tool:{name}":
            raise SdkExecutionError("Invalid SDK connector handlers")
        operations.add(name)


def tool_for(manifest: SdkManifest, operation: str) -> SdkTool:
    for tool in manifest["tools"]:
        if tool["operation_name"] == operation:
            return tool
    raise SdkExecutionError("Unknown SDK connector operation")


def snapshot_object(value: object, failure: str) -> dict[str, JsonValue]:
    try:
        checked = _JSON_OBJECT.validate_python(value, strict=True)
        json_snapshot(checked)
    except (ValueError, RecursionError):
        raise SdkExecutionError(failure) from None
    return checked


def validated_arguments(
    schema: dict[str, Any], arguments: dict[str, JsonValue], failure: str,
) -> dict[str, JsonValue]:
    if not isinstance(arguments, dict) or {"configuration", "context"}.intersection(arguments):
        raise SdkExecutionError(failure)
    if not within_input_budget(schema, arguments) or not arguments.keys() <= schema.get("properties", {}).keys():
        raise SdkExecutionError(failure)
    checked = snapshot_object(arguments, failure)
    enforce_schema(schema, checked, failure)
    return checked


def checked_result(value: object) -> JsonValue:
    try:
        checked = _JSON_VALUE.validate_python(value, strict=True)
        json_snapshot(checked)
    except (ValueError, RecursionError):
        raise SdkExecutionError("Invalid SDK tool output") from None
    return checked


def enforce_schema(schema: dict[str, Any], value: JsonValue, failure: str) -> None:
    try:
        matches = validator_for(schema, default=Draft202012Validator)(schema, registry=Registry()).is_valid(value)
    except (Unresolvable, RecursionError):
        raise SdkExecutionError(failure) from None
    if not matches:
        raise SdkExecutionError(failure)


def http_operations_digest(operations: Mapping[str, object]) -> str:
    return sha256(json_snapshot(operations).encode("ascii")).hexdigest() if operations else ""


def json_snapshot(value: object) -> str:
    return _snapshot(value, sort_keys=True)


def manifest_snapshot(value: object) -> str:
    return _snapshot(value, sort_keys=False)


def _snapshot(value: object, *, sort_keys: bool) -> str:
    snapshot = dumps(value, allow_nan=False, sort_keys=sort_keys, separators=(",", ":"))
    if len(snapshot) > MAX_DOCUMENT_BYTES:
        raise ValueError("SDK JSON document exceeds size limit")
    return snapshot
