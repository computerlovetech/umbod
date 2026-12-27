import asyncio
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from runpy import run_path
from typing import Annotated, Any, Literal, Optional

import pytest
from pydantic_monty import Monty, MontyRuntimeError, MontySession, MountDir

from umbod_sdk.connectors import ConfigurationCheckResult, Connector, ToolFailure
from umbod_sdk.connectors.api.manifest import validate_manifest_schemas
from umbod_sdk.connectors.http import HttpContext


CONNECTOR_FILE = Path(__file__).with_name("fixtures") / "sdk_greeting.py"


@pytest.fixture
def greeting() -> dict[str, Any]:
    return run_path(str(CONNECTOR_FILE))


@pytest.fixture
def connector(greeting: dict[str, Any]) -> Connector:
    return greeting["connector"]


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
    greeting: dict[str, Any], monty_session: MontySession
) -> None:
    assert greeting["connector"].manifest()["tools"][0]["handler_id"] == "tool:greet"
    configuration = {"prefix": "Hello"}

    sandbox_result = monty_session.feed_run(
        "await greet(configuration=configuration, context=context, name=name)",
        inputs={"name": "Ada", "configuration": configuration},
    )
    greet = greeting["greet"]
    host_result = asyncio.run(greet(configuration=configuration, context=HttpContext(dispatch=_deny_dispatch), name="Ada"))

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
    greeting: dict[str, Any],
    monty_session: MontySession,
    prefix: str,
    expected: dict[str, object],
) -> None:
    assert greeting["connector"].manifest()["configuration_check_handler_id"] == "configuration_check"
    configuration = {"prefix": prefix}

    sandbox_result = monty_session.feed_run(
        "result = await check_greeting(configuration=configuration, context=context)\n"
        "{'valid': result.valid, 'message': result.message, 'field_messages': result.field_messages}",
        inputs={"configuration": configuration},
    )
    check = greeting["check_greeting"]
    host_result = asyncio.run(check(configuration=configuration, context=HttpContext(dispatch=_deny_dispatch)))

    assert type(host_result) is ConfigurationCheckResult
    assert sandbox_result == vars(host_result) == expected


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
        "ToolFailure(code=code).code",
        inputs={"code": code},
    )

    assert failure.code == code
    assert result == code


@pytest.mark.parametrize("code", ["unknown", "NOT_FOUND", " conflict", "", 0, ["not_found"]])
def test_tool_failure_rejects_invalid_codes(code: Any) -> None:
    with pytest.raises(ValueError, match="^Invalid SDK tool failure code$"):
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
        ({"type": "unknown"}, ValueError, "input_schema"),
        ({"$schema": "https://invalid.example/schema"}, ValueError, "input_schema"),
        ({"properties": {"configuration": {}}}, ValueError, "reserved 'configuration' parameter"),
        ({"allOf": [{"required": ["configuration"]}]}, ValueError, "input_schema"),
        (
            {"$ref": "#/$defs/arguments", "$defs": {"arguments": {"properties": {"configuration": {}}}}},
            ValueError,
            "input_schema",
        ),
        ({"$ref": "https://invalid.example/arguments"}, ValueError, "input_schema"),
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

    with pytest.raises(ValueError, match="input_schema"):
        connector.manifest()


def test_reference_must_not_hide_the_root_argument_list() -> None:
    connector = _connector(configuration={})
    connector.configuration_check(_check_configuration)
    schema = {"allOf": [{"$ref": "#/$defs/input"}], "$defs": {"input": {"required": ["key"]}}}
    connector.tool(name="read", description="Read a value.", input_schema=schema)(_extra_required)

    with pytest.raises(ValueError, match="input_schema"):
        connector.manifest()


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


@pytest.mark.parametrize("handler", [_synchronous, _missing_configuration, _missing_context])
def test_manifest_accepts_requested_host_parameters_without_invoking_them(handler: Callable[..., Any]) -> None:
    connector = _connector(configuration={})
    connector.configuration_check(handler)
    connector.tool(description="Read a value.")(handler)
    tool, = connector.manifest()["tools"]
    assert tool["operation_name"] == handler.__name__
    assert tool["input_schema"] == {"type": "object", "properties": {}, "required": [], "additionalProperties": False}


def test_inferred_inputs_use_only_public_parameters_and_preserve_order_and_scalar_defaults() -> None:
    connector = _connector(configuration={})
    connector.configuration_check(_check_configuration)

    @connector.tool(description="Read values.", parameters={"item": "Item.", "count": "Count."})
    def read(
        item: Annotated[str | None, "Overridden."], context: HttpContext, *,
        choices: Annotated[list[Literal["first", "last"]], "Choices."],
        count: int = -1, enabled: Annotated[bool, "Enabled."] = False,
        score: Annotated[Optional[float], "Score."] = None,
    ) -> str:
        pytest.fail("validation must not invoke handlers")

    tool, = connector.manifest()["tools"]
    assert tool["handler_id"] == "tool:read"
    assert "output_schema" not in tool
    schema = tool["input_schema"]
    assert tuple(schema["properties"]) == ("item", "choices", "count", "enabled", "score")
    assert schema == {
        "type": "object", "required": ["item", "choices"], "additionalProperties": False,
        "properties": {
            "item": {"type": ["string", "null"], "description": "Item."},
            "choices": {"type": "array", "items": {"type": "string", "enum": ["first", "last"]}, "description": "Choices."},
            "count": {"type": "integer", "description": "Count.", "default": -1},
            "enabled": {"type": "boolean", "description": "Enabled.", "default": False},
            "score": {"type": ["number", "null"], "description": "Score.", "default": None},
        },
    }


def test_inference_never_evaluates_annotation_expressions() -> None:
    connector = _connector(configuration={})

    def forbidden() -> type[str]:
        pytest.fail("annotations must not execute")

    def read(item: forbidden()) -> str:
        return item

    with pytest.raises(ValueError, match="Unsupported SDK annotation"):
        connector.tool(description="Read.", parameters={"item": "Item."})(read)


def test_inference_rejects_variadic_arguments() -> None:
    connector = _connector(configuration={})

    with pytest.raises(ValueError, match="Inference requires named parameters"):
        connector.tool(name="read", description="Read a value.")(_read_value)


def test_explicit_schema_can_derive_the_operation_name() -> None:
    connector = _connector(configuration={})
    connector.configuration_check(_check_configuration)
    connector.tool(description="Read a value.", input_schema={})(_read_value)
    assert connector.manifest()["tools"][0]["handler_id"] == "tool:_read_value"


def test_sdk_connector_rejects_duplicate_operation_names_without_replacing_handlers() -> None:
    connector = _connector(configuration={})
    connector.configuration_check(_check_configuration)
    connector.tool(name="read", description="Read a value.", input_schema={})(_read_value)
    original = connector.manifest()

    with pytest.raises(ValueError, match="duplicate tool operation name: read"):
        connector.tool(name="read", description="Read another value.", input_schema={})(_extra_required)

    assert original["tools"][0]["handler_id"] == "tool:read"
    assert connector.manifest() == original


def test_manifest_and_handler_lookup_follow_only_the_current_instance(connector: Connector) -> None:
    other = _connector(configuration={})
    assert other.configuration_check(_check_configuration) is _check_configuration
    assert other.tool(name="greet", description="Read a value.", input_schema={})(_read_value) is _read_value
    original = connector.manifest()
    assert [tool["operation_name"] for tool in other.manifest()["tools"]] == ["greet"]

    @other.tool(name="add", description="Add a key.", input_schema={"properties": {"key": {}}, "required": ["key"]}, output_schema={})
    async def add(*, configuration: dict[str, Any], context: HttpContext, key: str) -> str:
        return key

    first, second = other.manifest()["tools"]
    assert [first["operation_name"], second["operation_name"]] == ["greet", "add"]
    assert first["input_schema"] == {}
    assert "output_schema" not in first
    assert second["input_schema"] == {"properties": {"key": {}}, "required": ["key"]}
    assert second["output_schema"] == {}
    assert [first["handler_id"], second["handler_id"]] == ["tool:greet", "tool:add"]
    assert other.manifest()["configuration_check_handler_id"] == "configuration_check"
    assert connector.manifest() == original
    assert "tool:add" not in {tool["handler_id"] for tool in original["tools"]}


def test_explicit_parameter_metadata_is_rejected_without_registering_a_tool() -> None:
    connector = _connector(configuration={})
    connector.configuration_check(_check_configuration)
    decorate = connector.tool(name="read", description="Read a value.", input_schema={}, parameters={})
    with pytest.raises(ValueError, match="parameter metadata in input_schema"):
        decorate(_read_value)
    with pytest.raises(ValueError, match="requires at least one tool"):
        connector.manifest()


def test_sdk_connector_requires_a_configuration_check() -> None:
    connector = _connector(configuration={})
    connector.tool(name="read", description="Read a value.", input_schema={})(_read_value)

    with pytest.raises(ValueError, match="requires a configuration check"):
        connector.manifest()


@pytest.mark.parametrize("method", ["registration", "definition"])
def test_removed_projections_are_absent_in_both_runtimes(
    connector: Connector, monty_session: MontySession, method: str
) -> None:
    assert not hasattr(connector, method)
    with pytest.raises(MontyRuntimeError, match=rf"AttributeError: .*{method}"):
        monty_session.feed_run(f"connector.{method}()")


@pytest.mark.parametrize("option", ["icon", "extension"])
def test_explicit_connector_rejects_unsupported_constructor_options(option: str) -> None:
    with pytest.raises(TypeError, match=option):
        Connector(
            id="explicit",
            name="Explicit",
            description="Describe an SDK connector.",
            capability_description="Read a value.",
            configuration={},
            **{option: {}},
        )


def _connector(*, configuration: dict[str, Any]) -> Connector:
    return Connector(
        id="explicit",
        name="Explicit",
        description="Describe an SDK connector.",
        capability_description="Read a value.",
        configuration=configuration,
    )


async def _check_configuration(*, configuration: dict[str, Any], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()


async def _read_value(*, configuration: dict[str, Any], context: HttpContext, **arguments: object) -> str:
    return "value"
