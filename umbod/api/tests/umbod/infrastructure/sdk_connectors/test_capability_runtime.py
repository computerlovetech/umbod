from asyncio import Barrier, gather
from collections.abc import AsyncIterator
from dataclasses import replace

import pytest
import pytest_asyncio
from pydantic import JsonValue
from pydantic_monty import AsyncMonty
from umbod_sdk.connectors.api.http import HttpRequest, RawHttpResponse
from umbod_sdk.connectors.models import CheckMessage
from umbod_sdk.connectors.uploaded_file import create_uploaded_file

from umbod.core.connectors.sdk import (
    SdkConnectorRuntime,
    SdkExecutionError,
    SdkExecutionLimits,
    SdkFailureCode,
    SdkOutputError,
    SdkToolFailure,
    PreparedSdkConnector,
)
from umbod.core.connectors.sdk.targets import OFFLINE_HTTP, HttpBinding, TargetBinding, TargetRegistry, http_target
from umbod.core.connectors.sdk.targets.read_policy import ReadOperation, restrict_read_bindings
from umbod.core.connectors.sdk.validation import json_snapshot
from umbod.infrastructure.sdk_connectors import MontySdkSandbox, sdk_mount
from umbod.infrastructure.sdk_connectors.bindings import SDK_BINDINGS


pytestmark = pytest.mark.asyncio(loop_scope="module")

_HEADER = """
from umbod_sdk.connectors import ConfigurationCheckResult, Connector, ToolFailure, UploadedFile
from umbod_sdk.connectors.http import HttpContext

empty = {"type": "object", "properties": {}, "additionalProperties": False}
connector = Connector(
    id="library",
    name="Library",
    description="Local library.",
    capability_description="Read documents.",
    configuration=empty,
    http_targets={"library": "Document status"},
)

@connector.configuration_check
async def check(*, configuration: dict[str, object], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()
"""

_PROMPT = """
@connector.prompt(
    name="view",
    description="Describe a document.",
    input_schema={
        "type": "object",
        "properties": {"title": {"type": "string"}, "language": {"type": "string"}},
        "required": ["title"],
        "additionalProperties": False,
    },
)
async def describe(*, configuration: dict[str, object], context: HttpContext, title: str, language: str = "en") -> str:
    return language + ": " + title
"""

_RESOURCE = """
@connector.resource("docs://library", name="view", description="Library overview.", input_schema=empty)
async def overview(*, configuration: dict[str, object], context: HttpContext) -> str:
    return "Overview"
"""

_DETAIL = """
@connector.resource(
    "docs://library/{shelf}/books/{book}",
    name="book",
    description="Find a book.",
    input_schema={
        "type": "object",
        "properties": {"book": {"type": "string"}, "shelf": {"type": "string"}},
        "required": ["book", "shelf"],
        "additionalProperties": False,
    },
)
async def book_details(*, configuration: dict[str, object], context: HttpContext, shelf: str, book: str) -> list[str]:
    return ["failure", shelf, book]
"""

_UPLOAD = """
@connector.tool(name="view", description="Inspect a document.", upload="document")
async def inspect(*, configuration: dict[str, object], context: HttpContext, document: UploadedFile) -> object:
    data = document.read()
    for start in range(6, len(data) - 1, 65536):
        end = min(start + 65536, len(data) - 1)
        if data[start:end] != bytes(end - start):
            return "Unexpected document bytes"
    return [document.filename, document.media_type, document.size, len(data), data[:5] == b"%PDF-", data[5], data[-1]]
"""

_ORDINARY = """
@connector.tool(name="list_books", description="List books.", input_schema=empty)
async def list_books(*, configuration: dict[str, object], context: HttpContext) -> str:
    return "Books"
"""

_SETTINGS = """
{
    "type": "object",
    "properties": {
        "workspace": {"type": "string", "minLength": 2, "maxLength": 8},
        "copies": {"type": "integer", "minimum": 1, "maximum": 3},
        "scale": {"type": "number", "enum": [0.5, 1.0]},
        "enabled": {"type": "boolean"},
    },
    "required": ["workspace", "copies", "scale", "enabled"],
    "additionalProperties": False,
}
"""
_CONFIGURED = _HEADER.replace("configuration=empty", "configuration=" + _SETTINGS) + _RESOURCE.replace(
    'return "Overview"', "return configuration",
)
_VALID: dict[str, JsonValue] = {"workspace": "team", "copies": 1, "scale": 0.5, "enabled": True}


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def sandbox() -> AsyncIterator[MontySdkSandbox]:
    with sdk_mount() as mount:
        async with AsyncMonty(max_processes=2) as pool:
            yield MontySdkSandbox(pool, mount, SDK_BINDINGS)


@pytest.fixture
def runtime(sandbox: MontySdkSandbox) -> SdkConnectorRuntime:
    return SdkConnectorRuntime(sandbox, SdkExecutionLimits(5), TargetRegistry(http_target(5)))


async def test_snapshot_dispatches_equal_names_by_kind_even_with_shadowed_methods(runtime: SdkConnectorRuntime) -> None:
    source = _HEADER + _PROMPT + _RESOURCE + _UPLOAD + """
connector.manifest = check
connector._handler = check
locals = check
zip = check
"""
    prepared = await runtime.prepare(source)
    assert await runtime.render_prompt(prepared, "view", {}, {"title": "Atlas"}, OFFLINE_HTTP) == "en: Atlas"
    assert await runtime.read_resource(prepared, "docs://library", {}, OFFLINE_HTTP) == "Overview"
    document = create_uploaded_file("book.pdf", "application/pdf", b"%PDF-12")
    assert await runtime.invoke_upload(prepared, "view", {}, document, OFFLINE_HTTP) == [
        "book.pdf", "application/pdf", 7, 7, True, 49, 50,
    ]


@pytest.mark.parametrize("corruption", [
    "connector = check",
    "connector._connection_options['tools'] = []",
    "connector._target_options['connection_test'] = 'ping'",
    "connector._prompts[0] = {}",
    "connector._resources[0].options['hidden'] = 1",
    "connector._tools[0].options['input_schema'] = {}",
    "connector._prompts[0].function = 1",
])
async def test_snapshot_rejects_impostors_and_corrupt_records(runtime: SdkConnectorRuntime, corruption: str) -> None:
    source = _HEADER + _PROMPT + _RESOURCE + _UPLOAD + corruption
    with pytest.raises(SdkExecutionError, match=r"^SDK connector execution failed[.]$"):
        await runtime.prepare(source)


@pytest.mark.parametrize("value", [True, False])
async def test_synchronous_boolean_check_uses_only_configuration(runtime: SdkConnectorRuntime, value: bool) -> None:
    source = _HEADER.split("@connector.configuration_check")[0] + f"""
@connector.configuration_check
def check(configuration: dict) -> bool:
    return {value} and configuration == {{}}
""" + _ORDINARY
    result = await runtime.check_configuration(await runtime.prepare(source), {})
    assert result.valid is value
    assert result.message == (CheckMessage.ABSENT if value else "Configuration check failed.")


async def test_explicit_omission_and_kwargs_never_inject_unrequested_keywords(runtime: SdkConnectorRuntime) -> None:
    source = _HEADER + """
@connector.tool(
    description="Read filters.",
    input_schema={
        "type": "object",
        "properties": {
            "required": {"type": ["integer", "null"]},
            "optional": {"type": ["integer", "null"]},
            "limit": {"type": ["integer", "null"], "default": 7},
            "other-key": {"type": "string"},
            "enabled": {"type": "boolean"},
        },
        "required": ["required"],
        "additionalProperties": False,
    },
)
def filters(required: int | None, optional: int | None, *, limit: int | None = 7, **values: object) -> list:
    return [required, optional, limit, values]
"""
    prepared = await runtime.prepare(source)
    assert await runtime.invoke_tool(prepared, "filters", {}, {"required": None}) == [None, None, 7, {}]
    arguments = {"required": 0, "limit": None, "optional": 0, "other-key": "", "enabled": False}
    assert await runtime.invoke_tool(prepared, "filters", {}, arguments) == [0, 0, None, {"other-key": "", "enabled": False}]
    with pytest.raises(SdkExecutionError, match="arguments"):
        await runtime.invoke_tool(prepared, "filters", {}, {})


async def test_prompt_resource_and_upload_use_individual_injection_plans(runtime: SdkConnectorRuntime) -> None:
    source = _HEADER + """
@connector.prompt(name="show", description="Show.", input_schema=empty)
def show() -> str:
    return "ready"

async def display(configuration: dict) -> dict:
    return configuration

@connector.resource("docs://library", name="view", description="Read.", input_schema=empty)
def view(*, configuration: dict) -> object:
    return display(configuration)

@connector.tool(description="Inspect.", upload="document")
def inspect(*, document: UploadedFile) -> int:
    return document.size
"""
    prepared = await runtime.prepare(source)
    assert await runtime.render_prompt(prepared, "show", {}, {}, OFFLINE_HTTP) == "ready"
    assert await runtime.read_resource(prepared, "docs://library", {}, OFFLINE_HTTP) == {}
    document = create_uploaded_file("book.pdf", "application/pdf", b"%PDF-12")
    assert await runtime.invoke_upload(prepared, "inspect", {}, document, OFFLINE_HTTP) == 7


async def test_prompt_only_dispatch_uses_optional_defaults_and_explicit_arguments(runtime: SdkConnectorRuntime) -> None:
    prepared = await runtime.prepare(_HEADER + _PROMPT)
    assert prepared.manifest["tools"] == []
    assert not prepared.direct_only
    assert await runtime.render_prompt(prepared, "view", {}, {"title": "Atlas"}, OFFLINE_HTTP) == "en: Atlas"
    assert await runtime.render_prompt(prepared, "view", {}, {"title": "Atlas", "language": "da"}, OFFLINE_HTTP) == "da: Atlas"
    with pytest.raises(SdkExecutionError):
        await runtime.render_prompt(prepared, "describe", {}, {"title": "Atlas"}, OFFLINE_HTTP)


@pytest.mark.parametrize("arguments", [
    {}, {"title": 42}, {"title": "Atlas", "other": "extra"},
    {"title": "Atlas", "context": {}}, {"title": "Atlas", "configuration": {}},
])
async def test_prompt_rejects_missing_wrong_extra_or_hidden_arguments(
    runtime: SdkConnectorRuntime, arguments: dict[str, JsonValue],
) -> None:
    prepared = await runtime.prepare(_HEADER + _PROMPT)
    with pytest.raises(SdkExecutionError, match="arguments"):
        await runtime.render_prompt(prepared, "view", {}, arguments, OFFLINE_HTTP)


async def test_resource_only_dispatch_matches_fixed_and_template_uris_without_tool_decoding(
    runtime: SdkConnectorRuntime,
) -> None:
    prepared = await runtime.prepare(_HEADER + _RESOURCE + _DETAIL)
    assert prepared.manifest["tools"] == []
    assert [resource["name"] for resource in prepared.manifest["resources"]] == ["view", "book"]
    assert await runtime.read_resource(prepared, "docs://library", {}, OFFLINE_HTTP) == "Overview"
    uri = "docs://library/A-1/books/ref_5.2~"
    assert await runtime.read_resource(prepared, uri, {}, OFFLINE_HTTP) == ["failure", "A-1", "ref_5.2~"]


@pytest.mark.parametrize("uri", [
    "DOCS://library", "docs://Library", "docs://library/", "docs://library?view=1", "docs://library#view",
    "docs://library/../books/item", "docs://library/./books/item", "docs://library//books/item",
    "docs://library/contact/books/%2e%2e", "docs://library/contact/books/a\\b",
    "docs://user@library", "docs://library\n", "docs://library/contact/books/a/b",
])
async def test_resource_dispatch_never_normalizes_or_decodes_unmatched_uris(
    runtime: SdkConnectorRuntime, uri: str,
) -> None:
    prepared = await runtime.prepare(_HEADER + _RESOURCE + _DETAIL)
    with pytest.raises(SdkExecutionError):
        await runtime.read_resource(prepared, uri, {}, OFFLINE_HTTP)


@pytest.mark.parametrize("declaration", [_PROMPT, _DETAIL])
async def test_read_capabilities_reject_guest_regex_before_invocation(
    runtime: SdkConnectorRuntime, declaration: str,
) -> None:
    source = declaration.replace('{"type": "string"}', '{"type": "string", "pattern": "(a+)+$"}')
    with pytest.raises(SdkExecutionError, match="Invalid SDK connector manifest"):
        await runtime.prepare(_HEADER + source)


@pytest.mark.parametrize("substitute", ["check", "lambda: 'substitute'"])
async def test_preparation_rejects_replaced_handler_even_when_callable(
    runtime: SdkConnectorRuntime, substitute: str,
) -> None:
    with pytest.raises(SdkExecutionError):
        await runtime.prepare(_HEADER + _RESOURCE + f"\nconnector._resources[0].function = {substitute}\n")


async def test_preparation_rejects_fixed_uri_overlapping_a_template(runtime: SdkConnectorRuntime) -> None:
    overlapping = _RESOURCE.replace("docs://library", "docs://library/A/books/Atlas")
    with pytest.raises(SdkExecutionError):
        await runtime.prepare(_HEADER + overlapping + _DETAIL)


@pytest.mark.parametrize("expression", ['{"secret": "not text"}', '"x" * 2097152'])
async def test_prompt_rejects_nontext_and_oversize_json(runtime: SdkConnectorRuntime, expression: str) -> None:
    prepared = await runtime.prepare(_HEADER + _PROMPT.replace('language + ": " + title', expression))
    with pytest.raises(SdkOutputError) as failure:
        await runtime.render_prompt(prepared, "view", {}, {"title": "Atlas"}, OFFLINE_HTTP)
    assert "secret" not in str(failure.value)


@pytest.mark.parametrize("expression", ['b"private"', '["x" * 2097152]'])
async def test_resource_rejects_non_json_and_oversize_json(runtime: SdkConnectorRuntime, expression: str) -> None:
    prepared = await runtime.prepare(_HEADER + _RESOURCE.replace('"Overview"', expression))
    with pytest.raises(SdkOutputError) as failure:
        await runtime.read_resource(prepared, "docs://library", {}, OFFLINE_HTTP)
    assert "private" not in str(failure.value)


async def test_offline_settings_check_cannot_request_and_only_returns_safe_field_messages(
    runtime: SdkConnectorRuntime,
) -> None:
    check = """
    result = await context.request_status("library", path=["status"], query=[])
    if result.get("error") != "invocation_closed":
        return ConfigurationCheckResult.valid()
    return ConfigurationCheckResult.invalid(
        message=configuration["workspace"],
        field_messages={"copies": "Choose a smaller batch.", "unknown": "Internal setting."},
    )
"""
    prepared = await runtime.prepare(_CONFIGURED.replace("    return ConfigurationCheckResult.valid()", check))
    checked = await runtime.check_configuration(prepared, _VALID)
    assert not checked.valid
    assert checked.message is CheckMessage.ABSENT
    assert checked.field_messages == {"copies": "Choose a smaller batch."}


async def test_settings_reach_the_handler_without_defaulting_or_conversion(runtime: SdkConnectorRuntime) -> None:
    prepared = await runtime.prepare(_CONFIGURED)
    assert (await runtime.check_configuration(prepared, _VALID)).valid
    result = await runtime.read_resource(prepared, "docs://library", _VALID, OFFLINE_HTTP)
    assert json_snapshot(result) == json_snapshot(_VALID)


@pytest.mark.parametrize("invalid", [
    {"workspace": "x"}, {"workspace": "123456789"}, {"scale": 0.75}, {"enabled": "true"},
])
async def test_settings_rejected_before_both_check_and_dispatch(
    runtime: SdkConnectorRuntime, invalid: dict[str, JsonValue],
) -> None:
    prepared = await runtime.prepare(_CONFIGURED)
    settings = {**_VALID, **invalid}
    with pytest.raises(SdkExecutionError, match="configuration"):
        await runtime.check_configuration(prepared, settings)
    with pytest.raises(SdkExecutionError, match="configuration"):
        await runtime.read_resource(prepared, "docs://library", settings, OFFLINE_HTTP)


async def test_default_upload_limit_delivers_binary_document_metadata_and_bytes(runtime: SdkConnectorRuntime) -> None:
    prepared = await runtime.prepare(_HEADER + _UPLOAD)
    assert prepared.direct_only
    limit = 10 * 1024 * 1024
    data = b"%PDF-\xff" + bytes(limit - 7) + b"\x80"
    document = create_uploaded_file("book.pdf", "application/pdf", data)
    assert await runtime.invoke_upload(prepared, "view", {}, document, OFFLINE_HTTP) == [
        "book.pdf", "application/pdf", limit, limit, True, 255, 128,
    ]


async def test_upload_and_ordinary_calls_are_not_interchangeable(runtime: SdkConnectorRuntime) -> None:
    prepared = await runtime.prepare(_HEADER + _ORDINARY + _UPLOAD)
    document = create_uploaded_file("book.pdf", "application/pdf", b"%PDF-1")
    assert await runtime.invoke_tool(prepared, "list_books", {}, {}, OFFLINE_HTTP) == "Books"
    with pytest.raises(SdkExecutionError, match="requires a file"):
        await runtime.invoke_tool(prepared, "view", {}, {}, OFFLINE_HTTP)
    with pytest.raises(SdkExecutionError, match="requires a file"):
        await runtime.invoke_tool(prepared, "view", {}, {"document": "forged"}, OFFLINE_HTTP)
    with pytest.raises(SdkExecutionError, match="does not accept a file"):
        await runtime.invoke_upload(prepared, "list_books", {}, document, OFFLINE_HTTP)


async def test_upload_uses_tool_failure_and_output_schema_contracts(runtime: SdkConnectorRuntime) -> None:
    document = create_uploaded_file("book.pdf", "application/pdf", b"%PDF-1")
    failure = _UPLOAD.partition("    data = document.read()")[0] + '    return ToolFailure(code="conflict")'
    prepared = await runtime.prepare(_HEADER + failure)
    assert await runtime.invoke_upload(prepared, "view", {}, document, OFFLINE_HTTP) == SdkToolFailure(
        SdkFailureCode.CONFLICT,
    )
    wrong_output = _UPLOAD.replace('upload="document"', 'upload="document", output_schema={"type": "string"}')
    prepared = await runtime.prepare(_HEADER + wrong_output)
    with pytest.raises(SdkOutputError):
        await runtime.invoke_upload(prepared, "view", {}, document, OFFLINE_HTTP)


class _Transport:
    def __init__(self, status: int, barrier: Barrier) -> None:
        self.paths: list[tuple[str, ...]] = []
        self._status = status
        self._barrier = barrier

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        self.paths.append(request.path)
        await self._barrier.wait()
        return RawHttpResponse(self._status, b"")


_BOUND_UPLOAD = """
@connector.tool(name="view", description="Inspect a document.", upload="document")
async def inspect(*, configuration: dict[str, object], context: HttpContext, document: UploadedFile) -> object:
    result = await context.request_status("library", path=[document.filename], query=[])
    return ["first", document.read()[-1], result["status"]]
"""


@pytest.mark.parametrize("data", [b"%PDF-12", b"wrong"], ids=["oversized", "bad-signature"])
async def test_invalid_uploads_never_reach_the_handler(sandbox: MontySdkSandbox, data: bytes) -> None:
    runtime = SdkConnectorRuntime(
        sandbox, SdkExecutionLimits(5), TargetRegistry(http_target(5)), maximum_uploaded_file_bytes=6,
    )
    prepared = await runtime.prepare(_HEADER + _BOUND_UPLOAD)
    document = create_uploaded_file("book.pdf", "application/pdf", data)
    transport = _Transport(200, Barrier(1))
    binding = HttpBinding(frozenset({"library"}), transport, {"library": "https://library.example"})
    with pytest.raises(SdkExecutionError, match="Invalid SDK upload"):
        await runtime.invoke_upload(prepared, "view", {}, document, binding)
    assert transport.paths == []


async def test_concurrent_prompts_isolate_arguments_handlers_and_bindings(runtime: SdkConnectorRuntime) -> None:
    handler = """
    response = await context.call("view", path={"title": title}, query={})
    return "first " + language + " " + str(response["status"])
"""
    header = _HEADER.replace("    configuration=empty,", """
    configuration=empty,
    http_operations={"view": {"target": "library", "method": "GET", "path": ["{title}"]}},
""")
    source = header + _PROMPT.replace('    return language + ": " + title', handler)
    first = await runtime.prepare(source)
    second = await runtime.prepare(source.replace('"first "', '"second "'))
    barrier = Barrier(2)
    left, right = _Transport(200, barrier), _Transport(201, barrier)

    def reads(prepared: PreparedSdkConnector, transport: _Transport) -> tuple[TargetBinding, ...]:
        origin = "https://library.example"
        binding = HttpBinding(frozenset({"library"}), transport, {"library": origin})
        approved = ReadOperation(
            source_sha256=prepared.source_sha256, operation_id="view", target_id="library", origin=origin,
        )
        return restrict_read_bindings((binding,), prepared, frozenset({approved}))

    results = await gather(
        runtime.render_prompt(first, "view", {}, {"title": "Atlas"}, *reads(first, left)),
        runtime.render_prompt(
            second, "view", {}, {"title": "Guide", "language": "da"}, *reads(second, right),
        ),
    )
    assert results == ["first en 200", "second da 201"]
    assert left.paths == [("Atlas",)]
    assert right.paths == [("Guide",)]


async def test_concurrent_uploads_isolate_handlers_documents_and_bindings(runtime: SdkConnectorRuntime) -> None:
    first = await runtime.prepare(_HEADER + _BOUND_UPLOAD)
    second = await runtime.prepare(_HEADER + _BOUND_UPLOAD.replace('"first"', '"second"'))
    barrier = Barrier(2)
    left, right = _Transport(200, barrier), _Transport(201, barrier)
    files = [create_uploaded_file(name, "application/pdf", data) for name, data in (
        ("a.pdf", b"%PDF-A"), ("b.pdf", b"%PDF-B"),
    )]
    results = await gather(
        runtime.invoke_upload(first, "view", {}, files[0], HttpBinding(frozenset({"library"}), left, {"library": "https://library.example"})),
        runtime.invoke_upload(second, "view", {}, files[1], HttpBinding(frozenset({"library"}), right, {"library": "https://library.example"})),
    )
    assert results == [["first", 65, 200], ["second", 66, 201]]
    assert left.paths == [("a.pdf",)]
    assert right.paths == [("b.pdf",)]


async def test_dispatch_rechecks_source_and_manifest_and_ignores_mutable_copies(runtime: SdkConnectorRuntime) -> None:
    prepared = await runtime.prepare(_HEADER + _PROMPT + _RESOURCE + _UPLOAD)
    manifest = prepared.manifest
    manifest["tools"][0].pop("upload")
    manifest["resources"][0]["uri_template"] = "docs://other"
    manifest["prompts"][0]["input_schema"].clear()
    assert prepared.direct_only
    assert await runtime.read_resource(prepared, "docs://library", {}, OFFLINE_HTTP) == "Overview"
    changed = replace(prepared, source=prepared.source.replace("Overview", "Other"))
    with pytest.raises(SdkExecutionError, match="source changed"):
        await runtime.render_prompt(changed, "view", {}, {"title": "Atlas"}, OFFLINE_HTTP)
    forged = prepared.manifest
    forged["prompts"][0]["description"] = "Changed"
    document = create_uploaded_file("book.pdf", "application/pdf", b"%PDF-1")
    with pytest.raises(SdkExecutionError, match="manifest changed"):
        await runtime.invoke_upload(replace(prepared, _manifest_json=json_snapshot(forged)), "view", {}, document, OFFLINE_HTTP)
