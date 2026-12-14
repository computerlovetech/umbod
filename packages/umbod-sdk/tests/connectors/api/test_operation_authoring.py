import asyncio
from pathlib import Path
from runpy import run_path
from typing import Any

import pytest
from pydantic_monty import AsyncMonty, ExternalModule, MountDir

from umbod_sdk.connectors import Connector
from umbod_sdk.connectors.api.manifest import validate_manifest_schemas
from umbod_sdk.connectors.http import HttpContext
from umbod_sdk.connectors.proxies import Model


CONNECTOR_FILE = Path(__file__).with_name("fixtures") / "portable_operations.py"


async def _echo(request: dict[str, Any]) -> dict[str, Any]:
    return request


def test_operation_manifest_and_call_match_in_cpython_and_monty(sdk_mount: MountDir) -> None:
    namespace = run_path(str(CONNECTOR_FILE))
    manifest = namespace["connector"].manifest()
    assert manifest["manifest_version"] == 2
    assert manifest["http_operations"] == namespace["operations"]

    async def verify() -> None:
        local = await namespace["rename"](configuration={}, context=HttpContext(dispatch=_echo))
        modules = {"http_binding": ExternalModule({"dispatch": _echo})}
        async with AsyncMonty() as pool, pool.checkout(external_modules=modules) as session:
            await session.feed_run("import umbod_sdk.connectors.http", mount=sdk_mount, cwd="/sdk")
            await session.feed_run(CONNECTOR_FILE.read_text())
            assert validate_manifest_schemas(await session.feed_run("connector.manifest()")) == manifest
            sandbox = await session.feed_run(
                "from http_binding import dispatch\n"
                "context = HttpContext(dispatch=dispatch)\n"
                "await rename(configuration={}, context=context)"
            )
        assert local == sandbox == {
            "operation": "change",
            "path": {"id": "123"},
            "query": {},
            "headers": {"x-view": "short"},
            "json_body": {"name": "x"},
        }

    asyncio.run(verify())


@pytest.mark.parametrize("operations", [{}, None, []])
def test_explicit_operations_require_a_nonempty_object(operations: Any) -> None:
    with pytest.raises(ValueError, match="http_operations"):
        Connector(
            id="items",
            name="Items",
            description="Manage items.",
            capability_description="Change item names.",
            configuration={},
            http_operations=operations,
        )


def test_native_connector_rejects_operations() -> None:
    with pytest.raises(TypeError, match="http_operations"):
        Connector(
            id="items",
            name="Items",
            description="Manage items.",
            capability_description="Change item names.",
            configuration=Model,
            http_operations=run_path(str(CONNECTOR_FILE))["operations"],
        )


def test_plugin_manifest_checks_operation_targets() -> None:
    namespace = run_path(str(CONNECTOR_FILE))
    namespace["operations"]["change"]["target"] = "undeclared"

    with pytest.raises(ValueError, match="HTTP operation .*change"):
        namespace["connector"].manifest()


@pytest.mark.parametrize("options", [{}, {"json_body": None}])
def test_call_preserves_repeated_query_values_and_body_presence(options: dict[str, Any]) -> None:
    context = HttpContext(dispatch=_echo)
    query: dict[str, str | list[str]] = {"label": ["first", "second"], "sort": "name"}
    result = asyncio.run(context.call("change", path={}, query=query, **options))

    assert result == {"operation": "change", "path": {}, "query": query, **options}


@pytest.mark.parametrize(
    "updates",
    [
        {"path": []},
        {"path": {"id": ["123"]}},
        {"path": {1: "123"}},
        {"query": []},
        {"query": {"page": 1}},
        {"query": {"label": ["first", 2]}},
        {"query": {1: "value"}},
        {"headers": []},
        {"headers": {"X-View": ["short"]}},
        {"headers": {1: "short"}},
        {"token_header": "X-API-Key"},
        {"json_body": {"value": float("nan")}},
        {"json_body": b"bytes"},
    ],
)
def test_invalid_calls_do_not_dispatch(updates: dict[str, Any]) -> None:
    context = HttpContext(dispatch=_echo)
    arguments = {"path": {}, "query": {}} | updates

    assert asyncio.run(context.call("change", **arguments)) == {"error": "invalid_request"}
