import asyncio
from pathlib import Path
from runpy import run_path
from typing import Any

import pytest
from pydantic_monty import AsyncMonty, ExternalModule, MountDir

from umbod_sdk.connectors import Connector
from umbod_sdk.connectors.api.http import HttpFormRequest, HttpRequest, HttpRequestBoundary, RawHttpResponse
from umbod_sdk.connectors.api.manifest import validate_manifest_schemas
from umbod_sdk.connectors.http import HttpContext
from umbod_sdk.connectors.proxies import Model


CONNECTOR_FILE = Path(__file__).with_name("fixtures") / "portable_operations.py"


async def _echo(request: dict[str, Any]) -> dict[str, Any]:
    return request


class RenameTransport:
    def __init__(self, status: int) -> None:
        self.status = status
        self.requests: list[HttpRequest] = []

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        self.requests.append(request)
        return RawHttpResponse(self.status, b'{"code":"taken","secret":true}', headers=(("etag", "v2"), ("Set-Cookie", "private")))


@pytest.mark.parametrize(("use_boundary", "status"), [(False, 204), (True, 204), (True, 409)])
def test_operation_manifest_and_call_match_in_cpython_and_monty(
    sdk_mount: MountDir, use_boundary: bool, status: int,
) -> None:
    namespace = run_path(str(CONNECTOR_FILE))
    manifest = namespace["connector"].manifest()
    assert manifest["manifest_version"] == 2
    assert manifest["http_operations"] == namespace["operations"]

    async def verify() -> None:
        boundary = HttpRequestBoundary(
            targets=manifest["http_targets"], operations=manifest["http_operations"], transport=RenameTransport(status),
        )
        dispatch = boundary.dispatch if use_boundary else _echo
        local = await namespace["rename"](configuration={}, context=HttpContext(dispatch=dispatch))
        modules = {"http_binding": ExternalModule({"dispatch": dispatch})}
        async with AsyncMonty() as pool, pool.checkout(external_modules=modules) as session:
            await session.feed_run("import umbod_sdk.connectors.http", mount=sdk_mount, cwd="/sdk")
            await session.feed_run(CONNECTOR_FILE.read_text())
            assert validate_manifest_schemas(await session.feed_run("connector.manifest()")) == manifest
            sandbox = await session.feed_run(
                "from http_binding import dispatch\n"
                "context = HttpContext(dispatch=dispatch)\n"
                "await rename(configuration={}, context=context)"
            )
        if use_boundary:
            body = {"kind": "json", "value": {"code": "taken"}} if status == 409 else {"kind": "no_content"}
            assert local == sandbox == {"status": status, "body": body, "headers": {"ETag": "v2"}}
            return
        assert local == sandbox == {
            "operation": "change",
            "path": {"id": "123"},
            "query": {},
            "headers": {"x-view": "short"},
            "json_body": {"name": "x"},
        }

    asyncio.run(verify())


def test_form_arguments_reach_the_host_unchanged_in_cpython_and_monty(sdk_mount: MountDir) -> None:
    namespace = run_path(str(CONNECTOR_FILE))

    async def verify() -> None:
        manifest = namespace["connector"].manifest()
        transport = RenameTransport(204)
        boundary = HttpRequestBoundary(
            targets=manifest["http_targets"], operations=manifest["http_operations"], transport=transport,
        )
        local = await namespace["submit"](configuration={}, context=HttpContext(dispatch=boundary.dispatch))
        modules = {"http_binding": ExternalModule({"dispatch": boundary.dispatch})}
        async with AsyncMonty() as pool, pool.checkout(external_modules=modules) as session:
            await session.feed_run("import umbod_sdk.connectors.http", mount=sdk_mount, cwd="/sdk")
            await session.feed_run(CONNECTOR_FILE.read_text())
            sandbox = await session.feed_run(
                "from http_binding import dispatch\n"
                "context = HttpContext(dispatch=dispatch)\n"
                "await submit(configuration={}, context=context)"
            )
        assert local == sandbox == {"status": 204, "body": {"kind": "no_content"}}
        expected = HttpFormRequest("api", "POST", ("items",), (), "status", b"tag=a+b&tag=%C3%B8%2B&name=")
        assert transport.requests == [expected, expected]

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
        {"error_schemas": {"404": {"type": "string"}}},
        {"error_statuses": [404]},
        {"json_body": {"value": float("nan")}},
        {"json_body": b"bytes"},
        {"form_body": None},
        {"form_body": []},
        {"form_body": {"": "x"}},
        {"form_body": {"key": []}},
        {"form_body": {"key": ["x", 1]}},
        {"form_body": {}, "json_body": None},
        {"form_body": {}, "request_encoding": "form"},
    ],
)
def test_invalid_calls_do_not_dispatch(updates: dict[str, Any]) -> None:
    context = HttpContext(dispatch=_echo)
    arguments = {"path": {}, "query": {}} | updates

    assert asyncio.run(context.call("change", **arguments)) == {"error": "invalid_request"}
