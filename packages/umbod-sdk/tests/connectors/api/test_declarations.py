import ast
import inspect
import re
from pathlib import Path

import pytest

from umbod_sdk.connectors import ConfigurationCheckResult, Connector


@pytest.fixture
def connector() -> Connector:
    connector = Connector(
        id="declarations",
        name="Declarations",
        description="Declaration validation.",
        capability_description="Read declared records.",
        configuration={"type": "object", "properties": {}, "additionalProperties": False},
    )

    @connector.configuration_check
    def check_configuration(configuration: dict[str, str]) -> ConfigurationCheckResult:
        return ConfigurationCheckResult.valid()

    return connector


def read_record() -> str:
    return "record"


@pytest.mark.parametrize(
    "first_options,second_options,operation_name",
    [
        ({"name": "shared"}, {"name": "shared"}, "shared"),
        ({}, {}, "read_record"),
        ({"name": "read_record"}, {}, "read_record"),
    ],
    ids=["explicit", "default", "explicit-default-collision"],
)
def test_declaration_rejects_duplicate_tool_operation_names(
    connector: Connector,
    first_options: dict[str, str],
    second_options: dict[str, str],
    operation_name: str,
) -> None:
    connector.tool(description="Read a record.", **first_options)(read_record)
    with pytest.raises(ValueError, match="duplicate tool operation name") as error:
        connector.tool(description="Read another record.", **second_options)(read_record)

    assert connector.id in str(error.value)
    assert operation_name in str(error.value)


def test_later_declarations_preserve_inferred_optional_fields_and_order(connector: Connector) -> None:
    connector.tool(description="Read a record.")(read_record)
    original = connector.manifest()["tools"]
    assert len(original) == 1

    @connector.tool(name="find", description="Find a record.", parameters={"key": "Record key."}, output_schema={})
    def find_record(configuration: dict[str, str], key: str | None = None) -> str:
        return key or "latest"

    first, second = connector.manifest()["tools"]
    assert first == original[0]
    assert [first["operation_name"], second["operation_name"]] == ["read_record", "find"]
    assert "output_schema" not in first
    assert second["output_schema"] == {}
    schema = second["input_schema"]
    assert schema["required"] == []
    assert schema["properties"] == {
        "key": {"type": ["string", "null"], "description": "Record key.", "default": None}
    }


def test_manifest_requires_at_least_one_capability(connector: Connector) -> None:
    with pytest.raises(ValueError, match="at least one tool, prompt or resource"):
        connector.manifest()


@pytest.mark.parametrize(
    "option,value,message",
    [
        ("descripton", "Read a value.", "unexpected keyword argument 'descripton'"),
        ("input_schema", [], "input_schema must be a JSON Schema object"),
        ("output_schema", False, "output_schema must be a JSON Schema object"),
    ],
)
def test_tool_rejects_invalid_options_before_decoration(
    connector: Connector, option: str, value: object, message: str
) -> None:
    with pytest.raises(TypeError, match=message):
        connector.tool(description="Read a value.", **{option: value})


@pytest.mark.parametrize("kind", ["prompt", "resource"])
@pytest.mark.parametrize("option", ["output_schema", "upload", "descripton"])
def test_explicit_decorators_reject_unknown_options(connector: Connector, kind: str, option: str) -> None:
    args = ("records://{record_id}",) if kind == "resource" else ()
    with pytest.raises(TypeError, match=rf"{kind}\(\).*unexpected keyword argument '{option}'"):
        getattr(connector, kind)(*args, description="Read a record.", **{option: {}})


@pytest.mark.parametrize("kind", ["prompt", "resource"])
def test_single_capability_exports_its_full_contract(connector: Connector, kind: str) -> None:
    schema = {
        "type": "object",
        "properties": {"record_id": {"type": "string", "description": "Record identifier."}},
        "required": ["record_id"],
        "additionalProperties": False,
    }
    options = {"name": "read", "description": "Read a record.", "input_schema": schema}
    if kind == "resource":
        options["uri_template"] = "records://items/{record_id}"

    @getattr(connector, kind)(**options)
    def read(record_id: str) -> str:
        return record_id

    manifest = connector.manifest()
    assert manifest["tools"] == []
    assert manifest["resources" if kind == "prompt" else "prompts"] == []
    assert manifest[kind + "s"] == [{**options, "handler_id": kind + ":read"}]


@pytest.mark.parametrize(
    "document",
    ["README.md", "src/umbod_sdk/skills/draft-agent-connector/references/packaged-source.md"],
)
def test_documented_connector_constructors_supply_required_arguments(document: str) -> None:
    package_root = Path(__file__).resolve().parents[3]
    markdown = (package_root / document).read_text()
    constructor_signature = inspect.signature(Connector)
    required_arguments = {
        name
        for name, parameter in constructor_signature.parameters.items()
        if parameter.default is inspect.Parameter.empty
        and parameter.kind
        not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    }
    constructors = [
        node
        for block in re.findall(r"```python\s*\n(.*?)```", markdown, flags=re.DOTALL)
        for node in ast.walk(ast.parse(block))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Connector"
    ]

    assert constructors, f"No Connector constructors found in {document}"
    for constructor in constructors:
        supplied_arguments = {keyword.arg for keyword in constructor.keywords}
        assert required_arguments <= supplied_arguments, (
            f"{document} constructor is missing {required_arguments - supplied_arguments}"
        )
