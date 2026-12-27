from inspect import Parameter, Signature
from typing import Any

import pytest

from umbod_sdk.connectors.api.manifest import validate_handler_signature, validate_manifest_schemas
from umbod_sdk.connectors.api.resource_uris import match_resource


def _schema(*names: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {name: {"type": "string"} for name in names},
        "additionalProperties": False,
    }


def _resource(template: str, *names: str, name: str = "read") -> dict[str, Any]:
    return {
        "name": name, "description": "Read", "handler_id": f"resource:{name}",
        "input_schema": _schema(*names) | {"required": list(names)}, "uri_template": template,
    }


@pytest.fixture
def wire() -> dict[str, Any]:
    return {
        "manifest_version": 3,
        "connector_id": "records",
        "display_name": "Records",
        "description": "Record lookup",
        "capability_description": "Read records",
        "configuration_schema": _schema(),
        "configuration_check_handler_id": "configuration_check",
        "http_targets": {},
        "tools": [{
            "operation_name": "read", "description": "Read", "handler_id": "tool:read",
            "input_schema": _schema(), "upload": "document", "output_schema": {"type": "string"},
        }],
        "prompts": [{
            "name": "read", "description": "Read", "handler_id": "prompt:read",
            "input_schema": _schema("query"),
        }],
        "resources": [_resource("docs://records/{key}", "key")],
    }


@pytest.mark.parametrize("kind", ["tools", "prompts", "resources"])
def test_one_kind_is_sufficient_and_returned_records_are_detached(wire: dict[str, Any], kind: str) -> None:
    for other in {"tools", "prompts", "resources"} - {kind}:
        wire[other] = []
    checked = validate_manifest_schemas(wire)
    assert checked == wire
    checked[kind][0]["input_schema"].clear()
    assert wire[kind][0]["input_schema"]


def test_equal_names_across_kinds_preserve_order_and_distinct_ids(wire: dict[str, Any]) -> None:
    wire["resources"].extend([
        _resource("docs://records", name="index"),
        _resource("docs://archive/{key}", "key", name="archive"),
    ])
    assert validate_manifest_schemas(wire) == wire


@pytest.mark.parametrize("kind", ["tools", "prompts", "resources"])
@pytest.mark.parametrize("change", ["duplicate", "missing", "unknown", "bad_id", "blank", "wrong_type", "not_list"])
def test_malformed_capabilities_are_rejected(wire: dict[str, Any], kind: str, change: str) -> None:
    record = wire[kind][0]
    match change:
        case "duplicate":
            wire[kind].append(record | ({"uri_template": "other://records/{key}"} if kind == "resources" else {}))
        case "missing":
            del record["input_schema"]
        case "unknown":
            record["direct_only"] = True
        case "bad_id":
            record["handler_id"] = "tool:other"
        case "blank":
            record["description"] = " "
        case "wrong_type":
            wire[kind] = [1]
        case "not_list":
            wire[kind] = {}
    with pytest.raises(ValueError, match="."):
        validate_manifest_schemas(wire)


@pytest.mark.parametrize("field", [
    "connector_id", "display_name", "description", "capability_description",
    "configuration_schema", "configuration_check_handler_id", "tools", "prompts", "resources",
])
def test_missing_wire_field_is_rejected(wire: dict[str, Any], field: str) -> None:
    del wire[field]
    with pytest.raises(ValueError, match="."):
        validate_manifest_schemas(wire)


@pytest.mark.parametrize("overrides", [
    {"unknown": "ignored"},
    {"connector_id": " "}, {"display_name": 1}, {"description": None}, {"capability_description": []},
    {"configuration_check_handler_id": "check"}, {"tools": [], "resources": [], "prompts": []},
    {"connection_test": "missing"}, {"connection_test": {}},
])
def test_invalid_manifest_is_rejected(wire: dict[str, Any], overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="."):
        validate_manifest_schemas(wire | overrides)


def test_version_three_requires_an_integer(wire: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="manifest_version must be 2 or 3"):
        validate_manifest_schemas(wire | {"manifest_version": 3.0})


def test_ordinary_tools_alone_require_version_two(wire: dict[str, Any]) -> None:
    del wire["tools"][0]["upload"]
    with pytest.raises(ValueError, match="Ordinary tools alone require manifest_version 2"):
        validate_manifest_schemas(wire | {"prompts": [], "resources": []})


@pytest.mark.parametrize("feature", ["prompts", "resources", "connection_test", "upload"])
def test_each_v3_field_prevents_version_downgrade(wire: dict[str, Any], feature: str) -> None:
    if feature == "connection_test":
        wire = _probe(wire)
    elif feature != "upload":
        del wire["tools"][0]["upload"]
    for field in {"prompts", "resources"} - {feature}:
        del wire[field]
    with pytest.raises(ValueError, match="require manifest_version 3"):
        validate_manifest_schemas(wire | {"manifest_version": 2})


@pytest.mark.parametrize("field,value", [
    ("upload", ""), ("upload", None), ("upload", "configuration"), ("upload", "context"),
    ("upload", "file-name"), ("upload", "class"), ("input_schema", _schema("file")),
    ("input_schema", _schema() | {"additionalProperties": 0}), ("input_schema", _schema() | {"required": []}),
    ("output_schema", {"type": "unknown"}),
])
def test_invalid_upload_declaration_is_rejected(wire: dict[str, Any], field: str, value: object) -> None:
    wire["tools"][0][field] = value
    with pytest.raises(ValueError, match="."):
        validate_manifest_schemas(wire)


@pytest.mark.parametrize("schema", [
    {}, _schema("context"), _schema("configuration"), _schema("class"), _schema("not-valid"),
    _schema() | {"required": ["key"]}, _schema("key") | {"required": ["key", "key"]},
    _schema() | {"properties": {"key": {"type": "integer"}}},
    _schema() | {"additionalProperties": True}, _schema() | {"patternProperties": {}},
    _schema() | {"properties": {"key": {"type": "string", "minLength": -1}}},
])
def test_closed_string_inputs_only(wire: dict[str, Any], schema: dict[str, Any]) -> None:
    wire["prompts"][0]["input_schema"] = schema
    with pytest.raises(ValueError, match="."):
        validate_manifest_schemas(wire)


@pytest.mark.parametrize("kind,field", [("prompts", "query"), ("resources", "key")])
@pytest.mark.parametrize("constraint", [
    {"pattern": "(a+)+$"}, {"allOf": [{"pattern": ".*"}]}, {"$ref": "#"}, {"$dynamicRef": "#"},
    {"format": "regex"}, {"const": {}}, {"enum": [1]}, {"unknown": True},
])
def test_read_schemas_exclude_patterns_references_and_nested_constraints(
    wire: dict[str, Any], kind: str, field: str, constraint: dict[str, Any],
) -> None:
    wire[kind][0]["input_schema"]["properties"][field].update(constraint)
    with pytest.raises(ValueError, match="string"):
        validate_manifest_schemas(wire)


@pytest.mark.parametrize("template", [
    "DOCS://records", "docs://", "docs://.", "docs://../item", "docs://user@records", "docs://records:443",
    "docs://récords", "docs://records/",
    "docs://records//item", "docs://records/.", "docs://records/..", "docs://records/%2e", "docs://records/a\\b",
    "docs://records/x?", "docs://records/x#", "docs://records/x\n", "docs://records/x y", "docs://records/ü",
])
def test_invalid_uri_is_never_normalized(wire: dict[str, Any], template: str) -> None:
    wire["resources"] = [_resource(template)]
    with pytest.raises(ValueError, match="URI"):
        validate_manifest_schemas(wire)
    assert match_resource("docs://records/{key}", template) is None


@pytest.mark.parametrize("template", [
    "docs://records/{key}/{key}", "docs://records/prefix{key}", "docs://records/{other}", "docs://records",
])
def test_placeholders_must_be_unique_whole_and_equal_to_schema(wire: dict[str, Any], template: str) -> None:
    wire["resources"] = [_resource(template, "key")]
    with pytest.raises(ValueError, match="URI"):
        validate_manifest_schemas(wire)


def test_placeholder_must_be_required(wire: dict[str, Any]) -> None:
    wire["resources"][0]["input_schema"]["required"] = []
    with pytest.raises(ValueError, match="URI"):
        validate_manifest_schemas(wire)


@pytest.mark.parametrize("other", [
    _resource("docs://records/report/index", name="fixed"),
    _resource("docs://records/{id}/index", "id", name="equivalent"),
    _resource("docs://records/report/{section}", "section", name="crossing"),
])
def test_overlapping_resource_templates_are_rejected(wire: dict[str, Any], other: dict[str, Any]) -> None:
    wire["resources"] = [_resource("docs://records/{key}/index", "key"), other]
    with pytest.raises(ValueError, match="Ambiguous"):
        validate_manifest_schemas(wire)


def test_matching_preserves_case_and_compares_every_literal(wire: dict[str, Any]) -> None:
    wire["resources"] = [
        _resource("docs://records/{key}/index", "key"),
        _resource("docs://records/{key}/body", "key", name="body"),
    ]
    assert validate_manifest_schemas(wire) == wire
    assert match_resource("docs://records", "docs://records") == {}
    assert match_resource("docs://records/{key}/body", "docs://records/A.~_-9/body") == {"key": "A.~_-9"}
    assert match_resource("docs://records/{key}/body", "docs://records/A/index") is None
    assert match_resource("docs://records/{key}", "docs://Records/A") is None
    assert match_resource("docs://records/{key}", "docs://records/{other}") is None


def _probe(wire: dict[str, Any]) -> dict[str, Any]:
    del wire["tools"][0]["upload"]
    return wire | {
        "prompts": [], "resources": [], "connection_test": "ping",
        "http_targets": {"api": "Records"},
        "http_operations": {"ping": {"target": "api", "method": "GET", "path": ["health"]}},
    }


def test_connection_test_alone_selects_version_three(wire: dict[str, Any]) -> None:
    probe = _probe(wire)
    assert validate_manifest_schemas(probe) == probe


@pytest.mark.parametrize("overrides", [
    {"path": ["{id}"]}, {"method": "HEAD"}, {"method": "POST", "request_schema": _schema()},
    {"query_schema": _schema("view")}, {"headers": {"X-View": {"type": "string"}}},
    {"response_schema": {"type": "string"}},
])
def test_probe_must_be_fixed_get(wire: dict[str, Any], overrides: dict[str, Any]) -> None:
    probe = _probe(wire)
    probe["http_operations"]["ping"].update(overrides)
    with pytest.raises(ValueError, match="connection_test"):
        validate_manifest_schemas(probe)


def _signature(*extra: Parameter) -> Signature:
    return Signature([
        Parameter("configuration", Parameter.KEYWORD_ONLY), Parameter("context", Parameter.KEYWORD_ONLY), *extra,
    ])


@pytest.mark.parametrize("extra", [
    (), (Parameter("document", Parameter.KEYWORD_ONLY, default=None),), (Parameter("document", Parameter.VAR_KEYWORD),),
    (Parameter("kwargs", Parameter.VAR_KEYWORD),), (Parameter("other", Parameter.KEYWORD_ONLY),),
    (Parameter("document", Parameter.KEYWORD_ONLY), Parameter("extra", Parameter.KEYWORD_ONLY, default=None)),
])
def test_upload_requires_exact_mandatory_named_parameter(extra: tuple[Parameter, ...]) -> None:
    with pytest.raises(ValueError, match="signature"):
        validate_handler_signature("tool:read", _signature(*extra), _schema(), upload="document")


def test_required_upload_and_omissible_prompt_argument_bind() -> None:
    validate_handler_signature(
        "tool:read", _signature(Parameter("document", Parameter.KEYWORD_ONLY)), _schema(), upload="document",
    )
    validate_handler_signature(
        "prompt:read", _signature(Parameter("query", Parameter.KEYWORD_ONLY, default="")), _schema("query"),
    )


def test_optional_prompt_argument_cannot_be_mandatory() -> None:
    with pytest.raises(ValueError, match="signature"):
        validate_handler_signature("prompt:read", _signature(Parameter("query", Parameter.KEYWORD_ONLY)), _schema("query"))
