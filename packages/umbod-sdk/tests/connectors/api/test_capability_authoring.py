import asyncio
from collections.abc import Iterator
from pathlib import Path
from runpy import run_path
from typing import Any

import pytest
from pydantic_monty import Monty, MontySession, MountDir

from umbod_sdk.connectors import Connector, UploadedFile
from umbod_sdk.connectors.api.manifest import validate_manifest_schemas
from umbod_sdk.connectors.uploaded_file import create_uploaded_file


SOURCE = Path(__file__).with_name("fixtures") / "sdk_capabilities.py"
EMPTY = {"type": "object", "properties": {}, "additionalProperties": False}
EXPORT = "connector.manifest()"


@pytest.fixture
def session(sdk_mount: MountDir) -> Iterator[MontySession]:
    with Monty() as pool, pool.checkout(limits={"max_feed_duration_secs": 5, "max_memory": 32_000_000}) as session:
        session.feed_run(
            "import umbod_sdk.connectors.http",
            mount=sdk_mount, cwd="/sdk",
        )
        session.feed_run(SOURCE.read_text())
        yield session


def test_equal_names_export_distinct_kind_qualified_handlers(session: MontySession) -> None:
    manifest = session.feed_run(EXPORT)
    assert manifest["manifest_version"] == 3
    assert manifest["connection_test"] == "ping"
    assert [prompt["handler_id"] for prompt in manifest["prompts"]] == ["prompt:read", "prompt:outline"]
    assert manifest["resources"][0]["uri_template"] == "library://documents/{key}"
    assert manifest["tools"] == [{
        "operation_name": "read",
        "description": "Read an uploaded file.",
        "handler_id": "tool:read",
        "input_schema": EMPTY,
        "upload": "document",
    }]
    assert manifest["resources"][0]["handler_id"] == "resource:read"
    assert session.feed_run("await explain(configuration={}, context=None)") == "Explain the document."
    assert session.feed_run("await lookup(configuration={}, context=None, key='abc')") == {"document": "abc"}


def test_file_bytes_and_metadata_reach_only_the_upload_handler(session: MontySession) -> None:
    document = create_uploaded_file("book.txt", "text/plain", b"page one")
    assert type(document) is UploadedFile
    read = run_path(str(SOURCE))["read"]
    expected = asyncio.run(read(configuration={}, context=None, document=document))
    actual = session.feed_run(
        "file = UploadedFile(filename, media_type, data)\n"
        "await read(configuration={}, context=None, document=file)",
        inputs={"filename": document.filename, "media_type": document.media_type, "data": document.read()},
    )
    assert actual == expected == ["book.txt", "text/plain", 8, 112, 101]


def test_export_matches_cpython_and_is_detached(session: MontySession) -> None:
    connector: Connector = run_path(str(SOURCE))["connector"]
    expected = validate_manifest_schemas(session.feed_run(EXPORT))
    manifest = connector.manifest()
    assert manifest == expected
    manifest["resources"][0]["input_schema"]["required"].clear()
    assert connector.manifest() == expected


async def _handler(*, configuration: dict[str, Any], context: object) -> str:
    return "ready"


@pytest.fixture
def connector() -> Connector:
    connector = Connector(
        id="records", name="Records", description="Manage records.",
        capability_description="Read records.", configuration=EMPTY,
    )
    connector.configuration_check(_handler)
    return connector


@pytest.mark.parametrize("kind", ["prompt", "resource"])
def test_single_kind_connector_preserves_first_registration_on_duplicate(connector: Connector, kind: str) -> None:
    args = ("records://all",) if kind == "resource" else ()
    decorate = getattr(connector, kind)(*args, name="read", description="Read.", input_schema=EMPTY)
    decorate(_handler)
    with pytest.raises(ValueError, match=f"duplicate {kind}"):
        decorate(_handler)
    manifest = connector.manifest()
    assert manifest["tools"] == []
    assert [record["handler_id"] for record in manifest[kind + "s"]] == [kind + ":read"]


@pytest.mark.parametrize("kind", ["prompt", "resource"])
def test_explicit_capabilities_reject_parameter_metadata(connector: Connector, kind: str) -> None:
    args = ("records://all",) if kind == "resource" else ()
    with pytest.raises(TypeError, match="parameters"):
        getattr(connector, kind)(*args, name="read", description="Read.", parameters={})


@pytest.mark.parametrize("key", ["input_schema", "parameters"])
def test_upload_cannot_be_combined_with_authored_arguments(connector: Connector, key: str) -> None:
    decorate = connector.tool(name="read", description="Read.", upload="file", **{key: {}})
    with pytest.raises(ValueError, match="upload"):
        decorate(_handler)


def test_probe_alone_upgrades_an_ordinary_tool_to_version_three() -> None:
    connector = Connector(
        id="records", name="Records", description="Manage records.",
        capability_description="Read records.", configuration=EMPTY,
        http_targets={"catalog": "Search the catalog."},
        http_operations={"ping": {"target": "catalog", "method": "GET", "path": ["status"]}},
        connection_test="ping",
    )
    connector.configuration_check(_handler)
    connector.tool(name="read", description="Read.", input_schema={})(_handler)
    manifest = connector.manifest()
    assert manifest["manifest_version"] == 3
    assert manifest["prompts"] == manifest["resources"] == []
    assert manifest["connection_test"] == "ping"


@pytest.mark.parametrize("kind", ["prompt", "resource"])
def test_export_checks_each_kind_against_its_declared_arguments(connector: Connector, kind: str) -> None:
    args = ("records://all/{key}",) if kind == "resource" else ()
    schema = {**EMPTY, "properties": {"key": {"type": "string"}}, "required": ["key"]}
    getattr(connector, kind)(*args, name="read", description="Read.", input_schema=schema)(_handler)
    with pytest.raises(ValueError, match=f"{kind}:read.*key"):
        connector.manifest()


def test_upload_requires_a_named_argument(connector: Connector) -> None:
    connector.tool(name="read", description="Read.", upload="file")(_handler)
    with pytest.raises(ValueError, match="file|upload"):
        connector.manifest()
