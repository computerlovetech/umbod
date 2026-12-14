import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from runpy import run_path
from typing import Any

import pytest
from jsonschema.exceptions import SchemaError
from pydantic_monty import Monty, MontySession, MountDir

from umbod_sdk.connectors import ConfigurationCheckResult, Connector, ToolFailure
from umbod_sdk.connectors.api.manifest import validate_manifest_schemas
from umbod_sdk.connectors.http import HttpContext


CONNECTOR_FILE = Path(__file__).with_name("fixtures") / "portable_greeting.py"


@pytest.fixture
def connector() -> Connector:
    return run_path(str(CONNECTOR_FILE))["connector"]


@pytest.fixture
def monty_session(sdk_mount: MountDir) -> Iterator[MontySession]:
    with Monty() as pool:
        with pool.checkout(limits={"max_feed_duration_secs": 5, "max_memory": 32_000_000}) as session:
            session.feed_run("import umbod_sdk.connectors.http", mount=sdk_mount, cwd="/sdk")
            session.feed_run(CONNECTOR_FILE.read_text())
            session.feed_run(
                "async def deny_dispatch(request: dict) -> dict:\n"
                "    raise AssertionError('offline connector dispatched HTTP')\n"
                "context = HttpContext(dispatch=deny_dispatch)"
            )
            yield session


async def _deny_dispatch(request: dict[str, Any]) -> dict[str, Any]:
    pytest.fail("offline connector dispatched HTTP")


def test_same_connector_source_exports_identical_manifest_in_cpython_and_monty(
    connector: Connector, monty_session: MontySession
) -> None:
    sandbox_manifest = validate_manifest_schemas(monty_session.feed_run("connector.manifest()"))

    assert sandbox_manifest == connector.manifest()


def test_same_connector_source_invokes_exported_tool_in_cpython_and_monty(
    connector: Connector, monty_session: MontySession
) -> None:
    manifest = connector.manifest()
    invocation = {"handler_id": manifest["tools"][0]["handler_id"], "arguments": {"name": "Ada"}}
    configuration = {"prefix": "Hello"}

    sandbox_result = monty_session.feed_run(
        'await connector._handler(invocation["handler_id"])(configuration=configuration, context=context, **invocation["arguments"])',
        inputs={"invocation": invocation, "configuration": configuration},
    )
    host_result = asyncio.run(connector._handler(invocation["handler_id"])(
        configuration=configuration, context=HttpContext(dispatch=_deny_dispatch), **invocation["arguments"]
    ))

    assert sandbox_result == host_result == "Hello, Ada"


@pytest.mark.parametrize(
    "prefix,expected",
    [
        ("Hello", {"valid": True, "message": None, "field_messages": {}}),
        (" ", {
            "valid": False,
            "message": "Check the greeting settings.",
            "field_messages": {"prefix": "Enter a greeting prefix."},
        }),
    ],
)
def test_same_configuration_check_factories_in_cpython_and_monty(
    connector: Connector,
    monty_session: MontySession,
    prefix: str,
    expected: dict[str, object],
) -> None:
    handler_id = connector.manifest()["configuration_check_handler_id"]
    configuration = {"prefix": prefix}

    sandbox_result = monty_session.feed_run(
        "from umbod_sdk.connectors._portable_check_result import _export_configuration_check_result\n"
        "_export_configuration_check_result(await connector._handler(handler_id)(configuration=configuration, context=context))",
        inputs={"handler_id": handler_id, "configuration": configuration},
    )
    host_result = asyncio.run(connector._handler(handler_id)(
        configuration=configuration, context=HttpContext(dispatch=_deny_dispatch)
    ))

    assert type(host_result) is ConfigurationCheckResult
    assert sandbox_result == host_result.model_dump() == expected


@pytest.mark.parametrize(
    "expression",
    ["True", "False", "{'valid': True, 'message': None, 'field_messages': {}}", "ConfigurationCheckResult()"],
)
def test_mounted_check_export_rejects_non_sdk_results(monty_session: MontySession, expression: str) -> None:
    result = monty_session.feed_run(
        "from umbod_sdk.connectors._portable_check_result import _export_configuration_check_result\n"
        "class ConfigurationCheckResult:\n"
        "    def __init__(self):\n"
        "        self.valid = True\n"
        "        self.message = None\n"
        "        self.field_messages = {}\n"
        f"_export_configuration_check_result({expression})"
    )

    assert result is None


@pytest.mark.parametrize("code", [
    "invalid_input",
    "not_found",
    "conflict",
    "dependency_unavailable",
    "rate_limited",
    "permission_denied",
    "business_rule_rejected",
])
def test_failure_codes_in_cpython_and_monty(monty_session: MontySession, code: str) -> None:
    failure = ToolFailure(code=code)
    result = monty_session.feed_run(
        "from umbod_sdk.connectors import ToolFailure\n"
        "from umbod_sdk.connectors._portable_tool_result import _export_tool_result\n"
        "_export_tool_result(ToolFailure(code=code))",
        inputs={"code": code},
    )

    assert failure.code == code
    assert result == ["failure", code]


@pytest.mark.parametrize("code", ["unknown", "NOT_FOUND", " conflict", "", 0, ["not_found"]])
def test_tool_failure_rejects_invalid_codes(code: Any) -> None:
    with pytest.raises(ValueError, match="^Invalid portable tool failure code$"):
        ToolFailure(code=code)


def test_tool_failure_rejects_custom_message() -> None:
    with pytest.raises(TypeError, match="message"):
        ToolFailure(code="conflict", message="private")


def test_connector_metadata_is_readable_in_cpython_and_monty(
    connector: Connector, monty_session: MontySession
) -> None:
    sandbox_metadata = monty_session.feed_run(
        "[connector.id, connector.name, connector.description, connector.capability_description, connector.configuration]"
    )

    assert sandbox_metadata == [
        connector.id,
        connector.name,
        connector.description,
        connector.capability_description,
        connector.configuration,
    ]


def test_manifest_is_versioned_json_with_stable_and_distinct_handler_ids(connector: Connector) -> None:
    manifest = connector.manifest()
    assert json.loads(json.dumps(manifest, allow_nan=False)) == manifest == connector.manifest()
    assert manifest["manifest_version"] == 2
    assert manifest["http_targets"] == {}
    assert manifest["connector_id"] == "greeting"
    first, second = manifest["tools"]
    assert [first["operation_name"], second["operation_name"]] == ["greet", "count"]
    assert first["output_schema"] == {"type": "string"}
    assert second["input_schema"] == {}
    assert "output_schema" not in second
    assert len({manifest["configuration_check_handler_id"], first["handler_id"], second["handler_id"]}) == 3


def test_manifest_returns_a_snapshot_of_its_schemas(connector: Connector) -> None:
    manifest = connector.manifest()
    manifest["tools"][0]["input_schema"]["required"].clear()

    assert connector.manifest()["tools"][0]["input_schema"]["required"] == ["name"]


def test_manifest_configuration_rejects_non_json_schema_values() -> None:
    connector = _connector(configuration={"default": float("nan")})
    connector.configuration_check(_check_configuration)
    connector.tool(name="read", description="Read a value.", input_schema={})(_read_value)

    with pytest.raises(ValueError, match="configuration_schema.default contains a non-JSON value"):
        connector.manifest()


@pytest.mark.parametrize(
    "schema,error,message",
    [
        ({"type": "unknown"}, SchemaError, "input_schema"),
        ({"$schema": "https://invalid.example/schema"}, SchemaError, "unsupported JSON Schema dialect"),
        ({"properties": {"configuration": {}}}, ValueError, "reserved 'configuration' parameter"),
        ({"allOf": [{"required": ["configuration"]}]}, ValueError, "reserved 'configuration' parameter"),
        (
            {"$ref": "#/$defs/arguments", "$defs": {"arguments": {"properties": {"configuration": {}}}}},
            ValueError,
            "reserved 'configuration' parameter",
        ),
        ({"$ref": "https://invalid.example/arguments"}, ValueError, "requires a local JSON Pointer"),
        ({"default": ("value",)}, ValueError, "non-JSON value"),
    ],
)
def test_manifest_rejects_invalid_explicit_input_schemas(
    schema: dict[str, Any], error: type[Exception], message: str
) -> None:
    connector = _connector(configuration={})
    connector.configuration_check(_check_configuration)
    connector.tool(name="read", description="Read a value.", input_schema=schema)(_read_value)

    with pytest.raises(error, match=message):
        connector.manifest()


def test_manifest_allows_configuration_fields_inside_nested_arguments() -> None:
    connector = _connector(configuration={})
    connector.configuration_check(_check_configuration)
    schema = {"properties": {"settings": {"properties": {"configuration": {"type": "string"}}}}}
    connector.tool(name="read", description="Read a value.", input_schema=schema)(_read_value)

    assert connector.manifest()["tools"][0]["input_schema"] == schema


@pytest.mark.parametrize("schema", [{"allOf": [{}]}, {"anyOf": [{}, {"required": ["key"]}]}, {"$ref": "#/$defs/input", "$defs": {"input": {}}}])
def test_composed_input_cannot_hide_a_required_handler_argument(schema: dict[str, Any]) -> None:
    connector = _connector(configuration={})
    connector.configuration_check(_check_configuration)
    connector.tool(name="read", description="Read a value.", input_schema=schema)(_extra_required)

    with pytest.raises(ValueError, match="key"):
        connector.manifest()


def test_referenced_required_argument_binds_to_the_tool() -> None:
    connector = _connector(configuration={})
    connector.configuration_check(_check_configuration)
    schema = {"allOf": [{"$ref": "#/$defs/input"}], "$defs": {"input": {"required": ["key"]}}}
    connector.tool(name="read", description="Read a value.", input_schema=schema)(_extra_required)

    assert connector.manifest()["tools"][0]["input_schema"] == schema


def _synchronous(*, configuration: dict[str, Any], context: HttpContext) -> None:
    pytest.fail("validation must not invoke handlers")


async def _missing_context(*, configuration: dict[str, Any]) -> None:
    pytest.fail("validation must not invoke handlers")


async def _missing_configuration(*, context: HttpContext) -> None:
    pytest.fail("validation must not invoke handlers")


async def _positional_only(configuration: dict[str, Any], context: HttpContext, /) -> None:
    pytest.fail("validation must not invoke handlers")


async def _extra_required(*, configuration: dict[str, Any], context: HttpContext, key: str) -> None:
    pytest.fail("validation must not invoke handlers")


@pytest.mark.parametrize(
    "handler,reason",
    [
        (_synchronous, "must be async"),
        (_missing_context, "context"),
        (_missing_configuration, "configuration"),
        (_positional_only, "positional"),
        (_extra_required, "key"),
    ],
)
@pytest.mark.parametrize("role", ["configuration_check", "tool:read"])
def test_manifest_rejects_incompatible_handlers_without_invoking_them(
    handler: Callable[..., Any], reason: str, role: str
) -> None:
    connector = _connector(configuration={})
    connector.configuration_check(handler if role == "configuration_check" else _check_configuration)
    connector.tool(name="read", description="Read a value.", input_schema={})(
        handler if role == "tool:read" else _read_value
    )

    with pytest.raises(ValueError, match=f"{role}.*{reason}"):
        connector.manifest()


def test_manifest_rejects_tool_that_cannot_accept_a_declared_optional_argument() -> None:
    connector = _connector(configuration={})
    connector.configuration_check(_check_configuration)
    connector.tool(name="read", description="Read a value.", input_schema={"properties": {"key": {}}})(
        _check_configuration
    )

    with pytest.raises(ValueError, match="tool:read.*key"):
        connector.manifest()


def test_portable_tool_requires_an_explicit_input_schema() -> None:
    connector = _connector(configuration={})

    with pytest.raises(ValueError, match="requires input_schema"):
        connector.tool(name="read", description="Read a value.")(_read_value)


def test_portable_tool_requires_an_explicit_name() -> None:
    connector = _connector(configuration={})

    with pytest.raises(ValueError, match="require an explicit name"):
        connector.tool(description="Read a value.", input_schema={})(_read_value)


def test_portable_connector_rejects_duplicate_operation_names() -> None:
    connector = _connector(configuration={})
    connector.tool(name="read", description="Read a value.", input_schema={})(_read_value)

    with pytest.raises(ValueError, match="duplicate tool operation name: read"):
        connector.tool(name="read", description="Read another value.", input_schema={})(_read_value)


def test_portable_connector_requires_a_configuration_check() -> None:
    connector = _connector(configuration={})
    connector.tool(name="read", description="Read a value.", input_schema={})(_read_value)

    with pytest.raises(ValueError, match="requires a configuration check"):
        connector.manifest()


def test_portable_connector_directs_trusted_registration_callers_to_manifest(connector: Connector) -> None:
    with pytest.raises(ValueError, match=r"use manifest\(\)"):
        connector.registration()


def _connector(*, configuration: dict[str, Any]) -> Connector:
    return Connector(
        id="explicit",
        name="Explicit",
        description="Describe a portable connector.",
        capability_description="Read a value.",
        configuration=configuration,
    )


async def _check_configuration(*, configuration: dict[str, Any], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()


async def _read_value(*, configuration: dict[str, Any], context: HttpContext, **arguments: object) -> str:
    return "value"
