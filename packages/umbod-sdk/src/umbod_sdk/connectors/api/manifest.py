from collections.abc import Iterator
from inspect import Parameter, Signature
from math import isfinite
from typing import Any, TypedDict, Unpack
from urllib.parse import quote, unquote

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.validators import validator_for
from referencing import Registry
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012, specification_with

from umbod_sdk.connectors.api._manifest_wire import (
    validate_upload_schema,
    validate_version_three_fields,
    validate_version_two_fields,
)
from umbod_sdk.connectors.api.handler_contract import HOST_PARAMETERS, NAMED_KINDS, HandlerPlan
from umbod_sdk.connectors.api.http_targets import HTTP_DECLARATIONS
from umbod_sdk.connectors.api.schema_policy import tool_input_schema_supported
from umbod_sdk.connectors.api.targets import TargetDeclarationRegistry
from umbod_sdk.connectors.capability_description import validate_capability_description


MANIFEST_TARGETS = TargetDeclarationRegistry((HTTP_DECLARATIONS,))


def validate_manifest_schemas(manifest: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        raise ValueError("Expected a manifest object")
    version = manifest.get("manifest_version")
    if type(version) is not int or version not in (2, 3):
        raise ValueError("manifest_version must be 2 or 3")
    try:
        for tool in manifest["tools"]:
            if "upload" not in tool:
                _check_sdk_input(tool["input_schema"], tool["operation_name"])
        checked = _copy_json_object(manifest, "manifest", set())
        MANIFEST_TARGETS.validate(checked)
        if version == 3:
            validate_version_three_fields(checked, MANIFEST_TARGETS.fields)
            for record in checked["prompts"] + checked["resources"]:
                _check_schema(record["input_schema"], f"{record['handler_id']} input_schema")
        else:
            validate_version_two_fields(checked)
        _check_common_schemas(checked)
        return checked
    except SchemaError as error:
        if version == 2:
            raise
        raise ValueError(error.message) from error
    except (AttributeError, KeyError, TypeError, RecursionError, OverflowError) as error:
        raise ValueError("Invalid SDK manifest") from error


def _check_sdk_input(schema: dict[str, Any], operation: str) -> None:
    if tool_input_schema_supported(schema):
        return
    location = f"tool '{operation}' input_schema"
    if isinstance(schema, dict):
        for name in sorted(HOST_PARAMETERS):
            if _declares_parameter(schema, name):
                raise ValueError(f"{location} cannot declare the reserved '{name}' parameter")
    raise ValueError(f"{location} is not a supported SDK input schema")


def _check_common_schemas(checked: dict[str, Any]) -> None:
    validate_capability_description(checked["capability_description"])
    _check_schema(checked["configuration_schema"], "configuration_schema")
    for tool in checked["tools"]:
        location = f"tool '{tool['operation_name']}'"
        _check_schema(tool["input_schema"], f"{location} input_schema")
        if "output_schema" in tool:
            _check_schema(tool["output_schema"], f"{location} output_schema")


class _HandlerOptions(TypedDict, total=False):
    upload: str


def validate_handler_signature(
    handler_id: str, parameters: Signature, schema: dict[str, Any], **options: Unpack[_HandlerOptions],
) -> HandlerPlan:
    if options.keys() - {"upload"}:
        raise TypeError("Unexpected handler signature option")
    upload = options.get("upload", "")
    failure = f"invalid SDK handler '{handler_id}' signature"
    named = {p.name: p for p in parameters.parameters.values() if p.kind in NAMED_KINDS}
    for parameter in parameters.parameters.values():
        if parameter.kind not in NAMED_KINDS and (parameter.kind != Parameter.VAR_KEYWORD or upload):
            raise ValueError(f"{failure}: positional-only and variadic parameters are not supported")
    injected = named.keys() & HOST_PARAMETERS
    if upload:
        validate_upload_schema(schema, upload)
        if named.keys() - injected != {upload} or named[upload].default is not Parameter.empty:
            raise ValueError(f"{failure}: expected a mandatory upload parameter")
        injected.add(upload)
    required = set(schema.get("required", []))
    properties = _schema_mapping(schema, "properties")
    declared = tuple(properties)
    if HOST_PARAMETERS.intersection(declared):
        raise ValueError(f"{failure}: reserved public parameter")
    omitted_nulls: list[str] = []
    for key, parameter in named.items():
        if key in injected or key not in properties:
            continue
        field = properties[key]
        if not isinstance(field, dict):
            raise ValueError(f"{failure}: expected a parameter schema")
        if parameter.default is not Parameter.empty:
            default = field.get("default", parameter.default)
            if type(default) is not type(parameter.default) or default != parameter.default:
                raise ValueError(f"{failure}: conflicting default for '{key}'")
        elif key not in required and _explicitly_nullable(field, schema):
            omitted_nulls.append(key)
    try:
        parameters.bind_partial(**dict.fromkeys(injected.union(declared)))
        parameters.bind(**dict.fromkeys(injected.union(required, omitted_nulls)))
    except TypeError as error:
        raise ValueError(f"{failure}: {error}") from error
    return HandlerPlan(
        handler_id, declared, tuple(omitted_nulls), "configuration" in injected, "context" in injected, upload,
    )


def _explicitly_nullable(field: dict[str, Any], schema: dict[str, Any]) -> bool:
    if "$ref" in field:
        field = schema.get("$defs", {}).get(field["$ref"].removeprefix("#/$defs/"), {})
    types = field.get("type")
    nullable = types == "null" or (isinstance(types, list) and "null" in types)
    if nullable:
        return Draft202012Validator(field, registry=Registry()).is_valid(None)
    return {"type": "null"} in field.get("anyOf", [])


def validate_tool_input_schema(schema: dict[str, Any], operation_name: str) -> dict[str, Any]:
    location = f"tool '{operation_name}' input_schema"
    checked = _copy_json_object(schema, location, set())
    _check_schema(checked, location)
    for current in _trusted_argument_schemas(checked, location):
        if _declares_parameter(current, "configuration"):
            raise ValueError(f"{location} cannot declare the reserved 'configuration' parameter")
    return checked


def _trusted_argument_schemas(schema: dict[str, Any], location: str) -> Iterator[dict[str, Any]]:
    specification = specification_with(schema["$schema"], default=DRAFT202012) if "$schema" in schema else DRAFT202012
    root = specification.create_resource(schema)
    registry: Registry[Any] = Registry()
    pending = [(schema, registry.resolver_with_root(root))]
    seen: set[int] = set()
    while pending:
        current, resolver = pending.pop()
        key = id(current)
        if key in seen:
            continue
        seen.add(key)
        yield current
        pending.extend(
            (child, resolver.in_subresource(specification.create_resource(child)))
            for child in _argument_subschemas(current)
        )
        for keyword in ("$ref", "$dynamicRef", "$recursiveRef"):
            if keyword in current:
                reference = _local_argument_reference(current[keyword], location)
                try:
                    resolved = resolver.lookup(reference)
                except Unresolvable:
                    raise ValueError(f"{location} has an unresolved argument schema reference: {reference}") from None
                if not isinstance(resolved.contents, (dict, bool)):
                    raise ValueError(f"{location} argument schema reference must resolve to a JSON Schema: {reference}")
                if isinstance(resolved.contents, dict):
                    pending.append((resolved.contents, resolved.resolver))


def _declares_parameter(schema: dict[str, Any], name: str) -> bool:
    required = schema.get("required", [])
    if name in _schema_mapping(schema, "properties") or (isinstance(required, list) and name in required):
        return True
    for keyword in ("dependentRequired", "dependencies"):
        for property_name, dependency in _schema_mapping(schema, keyword).items():
            if isinstance(dependency, list) and (property_name == name or name in dependency):
                return True
    return False


def _argument_subschemas(schema: dict[str, Any]) -> Iterator[dict[str, Any]]:
    for keyword in ("allOf", "anyOf", "oneOf", "extends"):
        value = schema.get(keyword, [])
        if isinstance(value, list):
            yield from (item for item in value if isinstance(item, dict))
        elif isinstance(value, dict):
            yield value
    for keyword in ("if", "then", "else"):
        if keyword in schema and isinstance(schema[keyword], dict):
            yield schema[keyword]
    for keyword in ("dependentSchemas", "dependencies"):
        yield from (item for item in _schema_mapping(schema, keyword).values() if isinstance(item, dict))


def _schema_mapping(schema: dict[str, Any], keyword: str) -> dict[str, Any]:
    value = schema.get(keyword)
    return value if isinstance(value, dict) else {}


def _local_argument_reference(reference: object, location: str) -> str:
    if reference == "#":
        return "#"
    fragment = unquote(reference[1:]) if isinstance(reference, str) and reference.startswith("#") else ""
    if not fragment.startswith("/"):
        raise ValueError(f"{location} requires a local JSON Pointer for argument schema references")
    return "#" + quote(fragment, safe="/~")


def _check_schema(schema: dict[str, Any], location: str) -> None:
    if not isinstance(schema, dict):
        raise ValueError(f"{location} must be a JSON Schema object")
    if "$schema" in schema and not isinstance(schema["$schema"], str):
        raise SchemaError(f"{location}: $schema must be a string")
    validator = validator_for(schema, default=None) if "$schema" in schema else Draft202012Validator
    if validator is None:
        raise SchemaError(f"{location} declares an unsupported JSON Schema dialect")
    try:
        validator.check_schema(schema)
    except SchemaError as error:
        raise SchemaError(f"{location}: {error.message}") from error


def _copy_json_value(value: object, location: str, ancestors: set[int]) -> Any:
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float and isfinite(value):
        return value
    if id(value) in ancestors:
        raise ValueError(f"{location} contains a circular JSON value")
    if isinstance(value, (dict, list)):
        ancestors.add(id(value))
        try:
            if isinstance(value, dict):
                return _copy_json_object(value, location, ancestors)
            return [
                _copy_json_value(item, f"{location}[{index}]", ancestors)
                for index, item in enumerate(value)
            ]
        finally:
            ancestors.remove(id(value))
    raise ValueError(f"{location} contains a non-JSON value")


def _copy_json_object(value: dict[Any, Any], location: str, ancestors: set[int]) -> dict[str, Any]:
    copied: dict[str, Any] = {}
    for key, item in value.items():
        if type(key) is not str:
            raise ValueError(f"{location} contains a non-string JSON object key")
        copied[key] = _copy_json_value(item, f"{location}.{key}", ancestors)
    return copied
