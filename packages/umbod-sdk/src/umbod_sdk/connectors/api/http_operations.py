import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from umbod_sdk.connectors.api.http_binary import validate_media_type
from umbod_sdk.connectors.api.http_headers import (
    MAX_HEADERS, validate_header_name, validate_header_value, validate_response_headers,
    validate_token_header_name, validate_token_slot,
)
from umbod_sdk.connectors.api.http_multipart import validate_file_fields
from umbod_sdk.connectors.api.http_path import checked_path
from umbod_sdk.connectors.declaration import is_http_target_id

BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
JSON_METHODS = BODY_METHODS
WRITE_METHODS = BODY_METHODS | {"DELETE"}
OPERATION_METHODS = WRITE_METHODS | {"GET", "HEAD"}
MAX_QUERY_PAIRS = 32
MAX_TOKEN_SLOTS = 16
MAX_ERROR_SCHEMAS = 16


@dataclass(frozen=True, repr=False)
class ResolvedHeaders:
    pairs: tuple[tuple[str, str], ...]
    token_headers: tuple[tuple[str, str], ...]
    response_headers: tuple[str, ...]


class QueryLimitExceeded(ValueError):
    pass


_FIELDS = {
    "target", "method", "path", "headers", "response_headers", "query_schema",
    "request_schema", "request_encoding", "request_media_type", "file_fields",
    "response_schema", "response_media_type", "error_schemas",
}
_SCALAR_TYPES = {"string", "integer", "number", "boolean", "null"}
_SCALAR_KEYS = {"type", "enum", "const"}
_OBJECT_KEYS = {"type", "properties", "required", "additionalProperties"}


def validate_http_operations(operations: object, targets: Mapping[str, object]) -> None:
    if not isinstance(operations, dict) or not 1 <= len(operations) <= 64:
        raise ValueError("http_operations requires 1 to 64 operations")
    for name, operation in operations.items():
        if not is_http_target_id(name) or not isinstance(operation, dict):
            raise ValueError("Invalid HTTP operation declaration")
        try:
            _validate_operation(operation, targets)
        except (ValueError, TypeError, RecursionError, SchemaError) as error:
            raise ValueError(f"Invalid HTTP operation '{name}'") from error
    for target_id in token_headers_by_target(operations):
        target = targets[target_id]
        if isinstance(target, dict) and "authentication" in target:
            raise ValueError("HTTP target authentication cannot be combined with token headers")


def _token_slot(schema: dict[str, Any]) -> str:
    if schema.keys() - {"source", "slot"}:
        raise ValueError("Unexpected token header fields")
    slot = schema.get("slot", "default")
    validate_token_slot(slot)
    return slot


def token_headers_by_target(operations: Mapping[str, dict[str, Any]]) -> dict[str, dict[str, str]]:
    tokens: dict[str, dict[str, str]] = {}
    slots_by_header: dict[tuple[str, str], str] = {}
    ordinary: set[tuple[str, str]] = set()
    for operation in operations.values():
        target = operation["target"]
        for name, schema in operation.get("headers", {}).items():
            key = (target, name.lower())
            if schema.get("source") != "token":
                ordinary.add(key)
                continue
            slot = _token_slot(schema)
            headers = tokens.setdefault(target, {})
            if headers.setdefault(slot, name) != name or slots_by_header.setdefault(key, slot) != slot:
                raise ValueError("Conflicting HTTP operation token headers for target")
            if len(headers) > MAX_TOKEN_SLOTS:
                raise ValueError("HTTP operation target exceeds 16 token slots")
    if ordinary.intersection(slots_by_header):
        raise ValueError("HTTP operation header conflicts with target token header")
    return tokens


def _validate_operation(operation: dict[str, Any], targets: Mapping[str, object]) -> None:
    method = operation.get("method")
    if operation.keys() - _FIELDS or operation.get("target") not in targets or method not in OPERATION_METHODS:
        raise ValueError("Expected a declared target and supported method")
    if "response_media_type" in operation:
        validate_media_type(operation["response_media_type"])
        if "response_schema" in operation:
            raise ValueError("Binary responses cannot have a JSON schema")
    if method == "HEAD" and operation.keys() & {"response_schema", "response_media_type", "error_schemas"}:
        raise ValueError("HEAD requires status-only responses")
    _validate_template(operation.get("path"))
    if "headers" in operation:
        _validate_headers(operation["headers"])
    if "response_headers" in operation:
        names = operation["response_headers"]
        if type(names) is not list or not names:
            raise ValueError("Expected a nonempty response header list")
        validate_response_headers(tuple(names))
    for key in ("query_schema", "request_schema", "response_schema"):
        if key in operation:
            _validate_schema(operation[key])
    if "error_schemas" in operation:
        _validate_error_schemas(operation["error_schemas"])
    if "query_schema" in operation:
        _validate_parameter_schema(operation["query_schema"])
    _validate_request_contract(operation)


def _validate_request_contract(operation: dict[str, Any]) -> None:
    encoding = operation.get("request_encoding", "json")
    if type(encoding) is not str or encoding not in ("json", "form", "binary", "multipart"):
        raise ValueError("Unsupported request encoding")
    if operation["method"] not in BODY_METHODS and operation.keys() & {"request_schema", "request_encoding"}:
        raise ValueError("Only POST, PUT and PATCH support a request body")
    if ("request_media_type" in operation) != (encoding == "binary"):
        raise ValueError("Only binary requests require request_media_type")
    if ("file_fields" in operation) != (encoding == "multipart"):
        raise ValueError("Only multipart requests require file_fields")
    if encoding == "binary":
        validate_media_type(operation["request_media_type"])
        if "request_schema" in operation:
            raise ValueError("Binary requests cannot have a schema")
    elif encoding == "multipart":
        schema = operation.get("request_schema", {})
        if schema:
            _validate_parameter_schema(schema)
        validate_file_fields(operation["file_fields"], schema.get("properties", {}))
    elif "request_encoding" in operation and "request_schema" not in operation:
        raise ValueError("Expected a request schema")
    elif encoding == "form":
        _validate_parameter_schema(operation["request_schema"])


def _validate_parameter_schema(schema: dict[str, Any]) -> None:
    if schema["type"] != "object" or not all(
        type(name) is str and name and (
            item["type"] == "string" or item["type"] == "array" and item["items"]["type"] == "string"
        )
        for name, item in schema["properties"].items()
    ):
        raise ValueError("Expected an object of strings or string arrays")


def _validate_error_schemas(schemas: object) -> None:
    if type(schemas) is not dict or not 1 <= len(schemas) <= MAX_ERROR_SCHEMAS:
        raise ValueError(f"Expected 1 to {MAX_ERROR_SCHEMAS} HTTP error schemas")
    for status, schema in schemas.items():
        if type(status) is not str or not re.fullmatch(r"[45][0-9]{2}", status):
            raise ValueError("Expected an exact HTTP error status")
        _validate_schema(schema)


def _validate_schema(schema: object) -> None:
    if len(json.dumps(schema, ensure_ascii=False, allow_nan=False).encode()) > 16384:
        raise ValueError("HTTP schema too large")
    Draft202012Validator.check_schema(schema)
    _validate_shape(schema)


def _checked_headers(headers: object) -> dict[str, Any]:
    if type(headers) is not dict or len(headers) > MAX_HEADERS:
        raise ValueError("Expected a bounded header object")
    names: set[str] = set()
    for name in headers:
        if type(name) is not str or name.lower() in names:
            raise ValueError("Duplicate HTTP header")
        names.add(name.lower())
    return headers


def _validate_headers(headers: object) -> None:
    declarations = _checked_headers(headers)
    if not declarations:
        raise ValueError("Expected header declarations")
    for name, schema in declarations.items():
        if isinstance(schema, dict) and schema.get("source") == "token":
            validate_token_header_name(name)
            _token_slot(schema)
            continue
        validate_header_name(name)
        _validate_header_schema(schema)


def _validate_header_schema(schema: object) -> None:
    if not isinstance(schema, dict) or schema.get("type") != "string":
        raise ValueError("Expected a string header schema")
    if schema.keys() == {"type", "const"}:
        validate_header_value(schema["const"])
    elif schema.keys() == {"type", "enum"}:
        values = schema["enum"]
        if not isinstance(values, list) or not values:
            raise ValueError("Expected header enum values")
        for value in values:
            validate_header_value(value)
        if len(set(values)) != len(values):
            raise ValueError("Duplicate header enum value")
    elif schema.keys() != {"type"}:
        raise ValueError("Unsupported header schema")


def _resolve_headers(operation: dict[str, Any], supplied: object) -> ResolvedHeaders:
    declarations = operation.get("headers", {})
    values: dict[str, str] = {}
    for name, value in _checked_headers(supplied).items():
        validate_header_name(name)
        validate_header_value(value)
        values[name.lower()] = value
    token_headers: list[tuple[str, str]] = []
    pairs: list[tuple[str, str]] = []
    for name, schema in declarations.items():
        if schema.get("source") == "token":
            token_headers.append((_token_slot(schema), name))
            continue
        if "const" in schema:
            value = schema["const"]
        elif name.lower() in values:
            value = values.pop(name.lower())
        else:
            raise ValueError("Missing header")
        if "enum" in schema and value not in schema["enum"]:
            raise ValueError("Invalid header choice")
        pairs.append((name, value))
    if values:
        raise ValueError("Unexpected header")
    return ResolvedHeaders(tuple(pairs), tuple(sorted(token_headers)), tuple(operation.get("response_headers", ())))


def _validate_template(path: object) -> None:
    for part in checked_path(path):
        if "{" in part or "}" in part:
            if not (part.startswith("{") and part.endswith("}") and is_http_target_id(part[1:-1])):
                raise ValueError("Expected whole-segment placeholders")


def _validate_shape(schema: object) -> None:
    if not isinstance(schema, dict):
        raise ValueError("Expected a typed schema")
    kind = schema.get("type")
    if kind == "object" and not schema.keys() - _OBJECT_KEYS:
        properties = schema.get("properties")
        if not isinstance(properties, dict) or schema.get("additionalProperties") is not False:
            raise ValueError("Expected a closed object schema")
        if set(schema.get("required", [])) - properties.keys():
            raise ValueError("Undeclared required property")
        for child in properties.values():
            _validate_shape(child)
    elif kind == "array" and schema.keys() == {"type", "items"}:
        _validate_shape(schema["items"])
    elif kind not in _SCALAR_TYPES or schema.keys() - _SCALAR_KEYS:
        raise ValueError("Unsupported HTTP operation schema")


def _response_contract(operation: dict[str, Any]) -> dict[str, Any]:
    if "response_media_type" in operation:
        return {"response_mode": "binary", "response_media_type": operation["response_media_type"]}
    if "response_schema" in operation:
        return {"response_mode": "json", "response_schema": operation["response_schema"]}
    return {"response_mode": "status"}


def resolve_operation(
    operation: dict[str, Any], call: Mapping[object, object]
) -> tuple[dict[str, Any], ResolvedHeaders]:
    expected = {"operation", "path", "query"}
    if "headers" in operation and "headers" in call:
        expected.add("headers")
    body_field = operation.get("request_encoding", "json") + "_body"
    if "request_schema" in operation or "request_encoding" in operation:
        expected.add(body_field)
    if call.keys() != expected:
        raise ValueError("Unexpected operation arguments")
    template = operation["path"]
    parameters = call["path"]
    placeholders = {part[1:-1] for part in template if part.startswith("{")}
    if not isinstance(parameters, dict) or parameters.keys() != placeholders:
        raise ValueError("Invalid path parameters")
    fields = {
        "method": operation["method"],
        "target": operation["target"],
        "path": [parameters[part[1:-1]] if part.startswith("{") else part for part in template],
        "query": _query_pairs(operation, call["query"]),
        **_response_contract(operation),
    }
    for key in ("request_schema", "request_media_type", "file_fields"):
        if key in operation:
            fields[key] = operation[key]
    if body_field in expected:
        fields[body_field] = call[body_field]
    return fields, _resolve_headers(operation, call.get("headers", {}))


def _query_pairs(operation: dict[str, Any], query: object) -> list[list[str]]:
    if not isinstance(query, dict):
        raise ValueError("Expected a query object")
    if "query_schema" not in operation:
        if query:
            raise ValueError("No query allowed")
        return []
    if len(query) > MAX_QUERY_PAIRS or sum(
        len(value) if isinstance(value, list) else 1 for value in query.values()
    ) > MAX_QUERY_PAIRS:
        raise QueryLimitExceeded
    if not Draft202012Validator(operation["query_schema"]).is_valid(query):
        raise ValueError("Invalid query")
    pairs: list[list[str]] = []
    for name, value in query.items():
        if isinstance(value, list) and not value:
            raise ValueError("Expected at least one query value")
        pairs.extend([name, item] for item in (value if isinstance(value, list) else [value]))
    return pairs


def project_response(schema: dict[str, Any], value: Any) -> Any:
    if schema["type"] == "object" and isinstance(value, dict):
        return {
            key: project_response(child, value[key])
            for key, child in schema["properties"].items() if key in value
        }
    if schema["type"] == "array" and isinstance(value, list):
        return [project_response(schema["items"], item) for item in value]
    return value
