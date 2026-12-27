from asyncio import CancelledError, Event, create_task, wait_for
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from re import findall

import pytest
import pytest_asyncio
from pydantic_monty import AsyncMonty
from umbod_sdk.connectors.api.http import (
    HttpBinaryRequest, HttpFormRequest, HttpJsonRequest, HttpMultipartRequest, HttpPostRequest, HttpRequest, RawHttpResponse,
)

from tests.persistence_runtime import prepared_inmemory_runtime
from tests.support.portable_inventory import http_inventory
from umbod.core.connectors.portable.managed.http_inventory import HTTP_INVENTORY
from umbod.core.connectors.portable import (
    PortableConnectorRuntime,
    PortableExecutionError,
    PortableExecutionLimits,
    PortableFailureCode,
    PortableOutputError,
    PortableToolFailure,
)
from umbod.core.connectors.portable.draft_validation import PortableDraftValidation
from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor, DatabaseDraftStore, DraftAuthor, PortableConnectorDrafts
from umbod.core.connectors.portable.managed import DatabaseManagedConnectorStore, ManagedConnectorReceipt, PortableConnectorSubmit
from umbod.core.connectors.portable.managed.pinned_source import DatabasePinnedPortableSourceReader, PinnedPortableBundle
from umbod.core.connectors.portable.managed.readiness import PortablePinnedInventoryUnsupported, prepare_portable_bundle
from umbod.core.connectors.portable.ports import PortableExecutionTimeout, PortableSession
from umbod.core.connectors.portable.targets import HttpBinding, InvocationBindings, SandboxBindings, TargetRegistry, http_target
from umbod.infrastructure.portable_connectors import MontyDraftSourceValidator, MontyPortableSandbox, portable_sdk_mount
from umbod.infrastructure.portable_connectors.bindings import HTTP_BINDING, PORTABLE_BINDINGS


pytestmark = pytest.mark.asyncio(loop_scope="module")

_FIXTURES = Path(__file__).with_name("fixtures")
_ISSUE_PATH = ("projects", "42", "issues")
_DENIED: frozenset[str] = frozenset()
_READ = frozenset({"tracker"})
_LIMITS = PortableExecutionLimits(deadline_seconds=4)


class RecordingTransport:
    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []
        self.replies: deque[RawHttpResponse | Exception] = deque()

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        self.requests.append(request)
        reply = self.replies.popleft()
        if isinstance(reply, Exception):
            raise reply
        return reply


class GatedTransport:
    def __init__(self) -> None:
        self.started = {project: Event() for project in ("42", "43")}
        self.cancelled = {project: Event() for project in self.started}
        self.release = Event()

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        project = request.path[1]
        self.started[project].set()
        try:
            await self.release.wait()
        except CancelledError:
            self.cancelled[project].set()
            raise
        return RawHttpResponse(200, b"[7]")


@asynccontextmanager
async def _open_sandbox() -> AsyncIterator[MontyPortableSandbox]:
    with portable_sdk_mount() as mount:
        async with AsyncMonty(max_processes=2) as pool:
            yield MontyPortableSandbox(pool, mount, PORTABLE_BINDINGS)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def sandbox() -> AsyncIterator[MontyPortableSandbox]:
    async with _open_sandbox() as shared:
        yield shared


@pytest_asyncio.fixture(loop_scope="module")
async def isolated_sandbox() -> AsyncIterator[MontyPortableSandbox]:
    async with _open_sandbox() as isolated:
        yield isolated


@pytest.fixture
def transport() -> RecordingTransport:
    return RecordingTransport()


@pytest.fixture
def runtime(sandbox: MontyPortableSandbox) -> PortableConnectorRuntime:
    return PortableConnectorRuntime(sandbox, _LIMITS, TargetRegistry(http_target(8)))


@pytest.fixture
def isolated_runtime(isolated_sandbox: MontyPortableSandbox) -> PortableConnectorRuntime:
    return PortableConnectorRuntime(isolated_sandbox, _LIMITS, TargetRegistry(http_target(8)))


def _source(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


async def _submit_items(source: str) -> PinnedPortableBundle:
    storage = await prepared_inmemory_runtime()
    try:
        drafts = PortableConnectorDrafts(DatabaseDraftStore(storage.database))
        caller = AdministratorDraftAuthor(DraftAuthor("https://accounts.example", "author"))
        revision = await drafts.create(caller, source)
        with portable_sdk_mount() as mount:
            async with AsyncMonty(max_processes=1) as pool:
                validation = PortableDraftValidation(drafts, MontyDraftSourceValidator(pool, mount, 8), 1)
                submitter = PortableConnectorSubmit(drafts, lambda: validation, DatabaseManagedConnectorStore(storage.database))
                receipt = await submitter.submit(caller, revision.draft_id, revision.revision_id)
        assert isinstance(receipt, ManagedConnectorReceipt)
        return await DatabasePinnedPortableSourceReader(storage.database).read_pinned_bundle(receipt.connector_id)
    finally:
        await storage.shutdown()


async def test_published_sdk_examples_submit_and_run_offline(
    runtime: PortableConnectorRuntime, transport: RecordingTransport,
) -> None:
    examples = files("umbod_sdk").joinpath("skills", "draft-agent-connector", "references", "portable-examples.md")
    labels, inventory = findall(r"```python\n([\s\S]*?)```", examples.read_text(encoding="utf-8"))
    offline = await prepare_portable_bundle(runtime, await _submit_items(labels))
    settings = {"prefix": "SKU"}
    assert (await runtime.check_configuration(offline, settings)).valid
    assert not (await runtime.check_configuration(offline, {"prefix": " "})).valid
    assert await runtime.invoke_tool(offline, "format_label", settings, {"number": 42}, HttpBinding(_DENIED, transport)) == "SKU-42"

    lookup = await prepare_portable_bundle(runtime, await _submit_items(inventory))
    assert (await runtime.check_configuration(lookup, {})).valid
    assert not transport.requests
    access = HttpBinding(frozenset({"catalog"}), transport)
    transport.replies.append(RawHttpResponse(200, b'{"name":"Lamp","private":"hidden"}'))
    assert await runtime.invoke_tool(lookup, "item_name", {}, {"sku": "42"}, access) == "Lamp"
    transport.replies.append(RawHttpResponse(404, b'{"code":"missing_item","trace":"hidden"}'))
    failure = await runtime.invoke_tool(lookup, "item_name", {}, {"sku": "43"}, access)
    assert failure == PortableToolFailure(PortableFailureCode.NOT_FOUND)
    assert [request.path for request in transport.requests] == [("items", "42"), ("items", "43")]


async def test_pinned_authentication_and_scopes_must_match_runtime_manifest(runtime: PortableConnectorRuntime) -> None:
    source = _source("hallo_world.py").replace(
        "http_targets={}",
        'http_targets={"api": {"description": "Manage items", "authentication": "oauth2", "scopes": ["write", "read"]},'
        '"public": {"description": "Read items", "authentication": "none"}}',
    )
    bundle = await _submit_items(source)
    target, public = bundle.targets.for_kind(HTTP_INVENTORY).declarations
    assert public.authentication == "none"
    assert target.authentication == "oauth2"
    assert target.scopes == ["read", "write"]
    await prepare_portable_bundle(runtime, bundle)

    for targets in (
        (target.model_copy(update={"scopes": ["read"]}), public),
        (target, public.model_copy(update={"authentication": "bearer"})),
    ):
        altered = replace(bundle, targets=http_inventory(*targets))
        with pytest.raises(PortablePinnedInventoryUnsupported):
            await prepare_portable_bundle(runtime, altered)


async def test_pinned_http_operation_is_closed_during_checks_and_projects_tool_response(
    runtime: PortableConnectorRuntime, transport: RecordingTransport,
) -> None:
    bundle = await _submit_items(_source("items.py"))
    prepared = await prepare_portable_bundle(runtime, bundle)
    assert (await runtime.check_configuration(prepared, {})).valid
    assert not transport.requests

    transport.replies.append(RawHttpResponse(
        200, b'{"name":"x","private":"hidden"}', headers=(("etag", '"revision-2"'), ("Set-Cookie", "private")),
    ))
    result = await runtime.invoke_tool(prepared, "rename", {}, {}, HttpBinding(frozenset({"api"}), transport))

    assert result == {"status": 200, "headers": {"ETag": '"revision-2"'}, "body": {"kind": "json", "value": {"name": "x"}}}
    assert bundle.targets.for_kind(HTTP_INVENTORY).declarations[0].token_headers == {"key": "X-API-Key", "secret": "X-API-Secret"}
    assert transport.requests == [HttpJsonRequest(
        "api", "PATCH", ("items", "123"), (), "json", b'{"name":"x"}',
        response_headers=("ETag",), error_statuses=(409,),
        headers=(("X-Version", "v2"),), token_headers=(("key", "X-API-Key"), ("secret", "X-API-Secret")),
    )]


async def test_pinned_form_operation_preserves_header_slots_and_response_contracts(
    runtime: PortableConnectorRuntime, transport: RecordingTransport,
) -> None:
    source = _source("items.py").replace(
        '"request_schema":', '"request_encoding": "form", "request_schema":',
    ).replace('json_body={"name": "x"}', 'form_body={"name": "café & tea"}')
    prepared = await prepare_portable_bundle(runtime, await _submit_items(source))
    transport.replies.append(RawHttpResponse(
        409, b'{"code":"stale_revision","trace":"hidden"}', headers=(("ETag", "v2"),),
    ))
    result = await runtime.invoke_tool(prepared, "rename", {}, {}, HttpBinding(frozenset({"api"}), transport))
    assert result == {
        "status": 409, "headers": {"ETag": "v2"}, "body": {"kind": "json", "value": {"code": "stale_revision"}},
    }
    assert transport.requests == [HttpFormRequest(
        "api", "PATCH", ("items", "123"), (), "json", b"name=caf%C3%A9+%26+tea",
        response_headers=("ETag",), error_statuses=(409,),
        headers=(("X-Version", "v2"),), token_headers=(("key", "X-API-Key"), ("secret", "X-API-Secret")),
    )]


@pytest.mark.parametrize("attachment", [True, False])
async def test_one_pinned_business_tool_transfers_bytes_between_external_services(
    runtime: PortableConnectorRuntime, transport: RecordingTransport, attachment: bool,
) -> None:
    bundle = await _submit_items(_source("reports.py"))
    prepared = await prepare_portable_bundle(runtime, bundle)
    assert [tool["operation_name"] for tool in prepared.manifest["tools"]] == ["archive_report"]
    content = bytes(range(256)) * (16 if attachment else 4096)
    transport.replies.extend([
        RawHttpResponse(200, content, content_type="application/pdf"), RawHttpResponse(201, b""),
    ])
    access = HttpBinding(frozenset({"billing", "records"}), transport)
    result = await runtime.invoke_tool(prepared, "archive_report", {}, {"attachment": attachment}, access)
    assert result == {"status": 201, "body": {"kind": "no_content"}}
    fetch, upload = transport.requests
    assert (fetch.target, fetch.response_mode, upload.target) == ("billing", "binary", "records")
    if attachment:
        assert isinstance(upload, HttpMultipartRequest)
        assert b'name="report"; filename="report.pdf"' in upload.body
        assert content in upload.body
    else:
        assert isinstance(upload, HttpBinaryRequest)
        assert upload.body == content and upload.media_type == "application/pdf"


@pytest.mark.parametrize("media_type, expected", [
    ("application/pdf", "policy_denied"), ("text/html", "response_contract_mismatch"),
])
async def test_transfer_stops_before_upload_for_unapproved_destination_or_unexpected_content(
    runtime: PortableConnectorRuntime, transport: RecordingTransport, media_type: str, expected: str,
) -> None:
    prepared = await runtime.prepare(_source("reports.py"))
    transport.replies.append(RawHttpResponse(200, b"private report", content_type=media_type))
    targets = {"billing"} if media_type == "application/pdf" else {"billing", "records"}
    result = await runtime.invoke_tool(
        prepared, "archive_report", {}, {"attachment": True}, HttpBinding(frozenset(targets), transport),
    )
    assert result == {"error": expected}
    assert [request.target for request in transport.requests] == ["billing"]


@pytest.mark.parametrize("field, key", [
    ("fetch", "response_media_type"), ("archive", "request_media_type"), ("attach", "file_fields"),
])
async def test_pinned_transfer_refuses_runtime_media_type_drift(
    runtime: PortableConnectorRuntime, field: str, key: str,
) -> None:
    replacement = {"report": "text/plain"} if key == "file_fields" else "text/plain"
    source = _source("reports.py") + f"""
import copy
runtime_manifest = copy.deepcopy(connector.manifest())
runtime_manifest["http_operations"]["{field}"]["{key}"] = {replacement!r}
connector.manifest = lambda: runtime_manifest
"""
    bundle = await _submit_items(source)
    with pytest.raises(PortablePinnedInventoryUnsupported):
        await prepare_portable_bundle(runtime, bundle)


async def test_pinned_error_contract_exposes_only_declared_data_to_the_handler(
    runtime: PortableConnectorRuntime, transport: RecordingTransport,
) -> None:
    prepared = await prepare_portable_bundle(runtime, await _submit_items(_source("items.py")))
    transport.replies.append(RawHttpResponse(
        409, b'{"code":"stale_revision","message":"untrusted","trace":"private"}', headers=(("etag", '"revision-3"'),),
    ))
    result = await runtime.invoke_tool(prepared, "rename", {}, {}, HttpBinding(frozenset({"api"}), transport))
    assert result == {
        "status": 409, "headers": {"ETag": '"revision-3"'}, "body": {"kind": "json", "value": {"code": "stale_revision"}},
    }
    assert len(transport.requests) == 1


@pytest.mark.parametrize("status, budget, methods, expected", [
    (200, 2, ["HEAD", "PATCH"], {"status": 204, "headers": {}, "body": {"kind": "no_content"}}),
    (404, 2, ["HEAD"], {"status": 404, "body": {"kind": "no_content"}}),
    (200, 1, ["HEAD"], {"error": "limit_exceeded"}),
])
async def test_one_tool_composes_two_operations_without_publishing_them(
    sandbox: MontyPortableSandbox, transport: RecordingTransport, status: int, budget: int,
    methods: list[str], expected: dict[str, object],
) -> None:
    runtime = PortableConnectorRuntime(sandbox, PortableExecutionLimits(4), TargetRegistry(http_target(budget)))
    source = _source("items.py").replace(
        '"change": {',
        '"exists": {"method": "HEAD", "path": ["items", "{id}"], "target": "api"}, "change": {',
    ).replace(
        '    return await context.call("change",',
        '    probe = await context.call("exists", path={"id": "123"}, query={})\n'
        '    if probe.get("status") != 200:\n        return probe\n'
        '    return await context.call("change",',
    )
    prepared = await runtime.prepare(source)
    transport.replies.extend([RawHttpResponse(status, b""), RawHttpResponse(204, b"")])
    result = await runtime.invoke_tool(prepared, "rename", {}, {}, HttpBinding(frozenset({"api"}), transport))

    assert [tool["operation_name"] for tool in prepared.manifest["tools"]] == ["rename"]
    assert [request.method for request in transport.requests] == methods
    assert result == expected


@pytest.mark.parametrize("change", [
    'runtime_manifest["http_operations"]["change"]["method"] = "PUT"',
    'runtime_manifest["http_operations"]["change"]["request_encoding"] = "form"',
    'runtime_manifest["http_operations"]["change"]["response_headers"] = ["Location"]',
    'runtime_manifest["http_operations"]["change"].pop("error_schemas")',
    'runtime_manifest.pop("http_operations")',
])
async def test_managed_preparation_refuses_drift_from_draft_http_operations(
    runtime: PortableConnectorRuntime, change: str,
) -> None:
    source = _source("items.py") + f"""
import copy
runtime_manifest = copy.deepcopy(connector.manifest())
{change}
connector.manifest = lambda: runtime_manifest
"""
    bundle = await _submit_items(source)

    with pytest.raises(PortablePinnedInventoryUnsupported):
        await prepare_portable_bundle(runtime, bundle)


@pytest.mark.parametrize("call, approved", [
    ('context.request_status("api", path=["items", "123"], query=[])', True),
    ('context.call("other", path={"id": "123"}, query={}, json_body={"name": "x"})', True),
    ('context.call("change", path={"id": "123"}, query={}, json_body={"name": "x"})', False),
])
async def test_http_operations_deny_raw_requests_unknown_operations_and_unapproved_targets(
    runtime: PortableConnectorRuntime, transport: RecordingTransport, call: str, approved: bool,
) -> None:
    source = _source("items.py").split("    return await context.call")[0] + "    return await " + call
    prepared = await runtime.prepare(source)
    access = HttpBinding(frozenset({"api"}) if approved else _DENIED, transport)

    assert await runtime.invoke_tool(prepared, "rename", {}, {}, access) == {"error": "policy_denied"}
    assert not transport.requests


async def test_invocation_refuses_changed_http_operations_after_preparation(
    runtime: PortableConnectorRuntime, transport: RecordingTransport,
) -> None:
    source = _source("items.py")
    prepared = await runtime.prepare(source)
    changed = await runtime.prepare(source.replace('"PATCH"', '"PUT"'))
    inconsistent = replace(prepared, _manifest_json=changed._manifest_json)

    with pytest.raises(PortableExecutionError, match="manifest changed after preparation"):
        await runtime.invoke_tool(inconsistent, "rename", {}, {}, HttpBinding(frozenset({"api"}), transport))
    assert not transport.requests


async def test_runtime_rejects_explicitly_empty_http_operations(runtime: PortableConnectorRuntime) -> None:
    source = _source("items.py") + """
runtime_manifest = connector.manifest()
runtime_manifest["http_operations"] = {}
connector.manifest = lambda: runtime_manifest
"""

    with pytest.raises(PortableExecutionError, match="Invalid portable connector manifest"):
        await runtime.prepare(source)


async def test_preparation_and_invocation_loading_cannot_send(runtime: PortableConnectorRuntime) -> None:
    source = _source("issue_tracker.py") + """
from umbod_http_binding import dispatch
assert (await dispatch({"target": "tracker", "method": "GET", "path": ["projects", "42"], "query": [], "response_mode": "status"})) == {"error": "invocation_closed"}
"""
    prepared = await runtime.prepare(source)
    assert prepared.manifest["manifest_version"] == 2
    assert not (await runtime.check_configuration(prepared, {"project": "42"})).valid


@pytest.mark.parametrize("check_request", [
    'await context.request_status("tracker", path=["projects", configuration["project"]], query=[])',
    'await context.post_status("tracker", path=["projects", configuration["project"]], query=[], '
    'json_body={}, request_schema={"type": "object"})',
])
async def test_offline_configuration_check_stays_closed_but_tool_uses_validated_relative_request(
    runtime: PortableConnectorRuntime, transport: RecordingTransport, check_request: str,
) -> None:
    source = _source("issue_tracker.py").replace(
        'await context.request_status("tracker", path=["projects", configuration["project"]], query=[])',
        check_request,
    )
    prepared = await runtime.prepare(source)
    transport.replies.append(RawHttpResponse(200, b"[7]"))

    assert not (await runtime.check_configuration(prepared, {"project": "42"})).valid
    assert await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, HttpBinding(_READ, transport)) == {
        "status": 200, "body": {"kind": "json", "value": [7]},
    }
    assert transport.requests == [
        HttpRequest("tracker", "GET", _ISSUE_PATH, (("label", "open"), ("label", "support")), "json"),
    ]


async def test_offline_tool_cannot_send_to_an_undeclared_target_even_with_host_approval(
    runtime: PortableConnectorRuntime, transport: RecordingTransport,
) -> None:
    source = _source("issue_tracker.py").replace(
        'http_targets={"tracker": "Read and create project issues"}', 'http_targets={}',
    )
    prepared = await runtime.prepare(source)

    assert prepared.manifest["http_targets"] == {}
    assert await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, HttpBinding(_READ, transport)) == {"error": "unknown_target"}
    assert not transport.requests


async def test_declared_target_without_host_approval_cannot_send(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    assert await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, HttpBinding(_DENIED, transport)) == {"error": "policy_denied"}
    assert not transport.requests


async def test_post_without_target_approval_cannot_send(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    assert await runtime.invoke_tool(prepared, "create", {"project": "42"}, {"title": "Fix"}, HttpBinding(_DENIED, transport)) == {
        "error": "policy_denied",
    }
    assert not transport.requests


async def test_target_approval_allows_post_with_validated_json(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))
    transport.replies.append(RawHttpResponse(201, b"hidden"))

    assert await runtime.invoke_tool(prepared, "create", {"project": "42"}, {"title": "Fix"}, HttpBinding(_READ, transport)) == {
        "status": 201, "body": {"kind": "no_content"},
    }
    assert transport.requests == [HttpPostRequest("tracker", "POST", _ISSUE_PATH, (), "status", b'{"title":"Fix"}')]


async def test_post_transport_timeout_reports_unknown_without_retry(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))
    transport.replies.append(TimeoutError("upstream diagnostic"))

    assert await runtime.invoke_tool(prepared, "create", {"project": "42"}, {"title": "Fix"}, HttpBinding(_READ, transport)) == {
        "error": "outcome_unknown",
    }
    assert len(transport.requests) == 1


async def test_invalid_upstream_json_is_not_exposed(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))
    transport.replies.append(RawHttpResponse(200, b'["private value"]'))

    assert await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, HttpBinding(_READ, transport)) == {
        "error": "response_contract_mismatch",
    }


async def test_invalid_invocation_is_rejected_before_transport(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    with pytest.raises(PortableExecutionError, match="Invalid portable configuration"):
        await runtime.check_configuration(prepared, {})
    with pytest.raises(PortableExecutionError, match="Invalid portable tool arguments"):
        await runtime.invoke_tool(prepared, "read", {"project": "42"}, {"context": "override"}, HttpBinding(_READ, transport))
    with pytest.raises(PortableExecutionError, match="Unknown portable connector operation"):
        await runtime.invoke_tool(prepared, "missing", {"project": "42"}, {}, HttpBinding(_READ, transport))
    assert not transport.requests


async def test_dispatch_is_isolated_between_connectors_with_identical_handler_ids(runtime: PortableConnectorRuntime) -> None:
    original = await runtime.prepare(_source("greeting.py"))
    other = await runtime.prepare(_source("greeting.py").replace(
        'if configuration["prefix"]:', 'if not configuration["prefix"]:',
    ).replace(' + ", " + ', ' + "! " + ') + """
@connector.tool(name="add", description="Add a key.", input_schema={})
async def add(*, configuration: dict, context: HttpContext) -> str:
    return "added"
""")
    configuration = {"prefix": "Hello"}
    assert not (await runtime.check_configuration(other, configuration)).valid
    assert (await runtime.check_configuration(original, configuration)).valid
    assert await runtime.invoke_tool(other, "greet", configuration, {"name": "Ada"}) == "Hello! Ada"
    assert await runtime.invoke_tool(other, "add", configuration, {}) == "added"
    with pytest.raises(PortableExecutionError, match="Unknown portable connector operation"):
        await runtime.invoke_tool(original, "add", configuration, {})
    assert await runtime.invoke_tool(original, "greet", configuration, {"name": "Ada"}) == "Hello, Ada"


async def test_sandbox_keeps_original_handler_after_duplicate_and_rejects_absent_id(sandbox: MontyPortableSandbox) -> None:
    source = _source("greeting.py") + """
async def replacement(*, configuration: dict, context: HttpContext, name: str) -> str:
    return "replacement"

try:
    connector.tool(name="greet", description="Replace greeting.", input_schema={})(replacement)
except ValueError:
    pass
else:
    raise AssertionError("Duplicate registration succeeded")
"""
    async with sandbox.open(source, InvocationBindings().sandbox) as session:
        manifest = await session.manifest()
        assert isinstance(manifest, dict)
        arguments = {"configuration": {"prefix": "Hello"}, "name": "Ada"}
        assert await session.run(manifest["tools"][0]["handler_id"], arguments) == "Hello, Ada"
        with pytest.raises(PortableExecutionError, match=r"^Portable connector execution failed[.]$"):
            await session.run("tool:add", arguments)


async def test_preparation_rejects_non_manifest(runtime: PortableConnectorRuntime) -> None:
    with pytest.raises(PortableExecutionError, match="Invalid portable connector manifest"):
        await runtime.prepare(_source("greeting.py") + "\nconnector.manifest = lambda: {'manifest_version': True}")


async def test_runtime_rejects_different_source_even_with_the_same_manifest(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("greeting.py"))
    different = replace(prepared, source=prepared.source.replace(' + ", " + ', ' + "! " + '))

    with pytest.raises(PortableExecutionError, match="source changed"):
        await runtime.invoke_tool(different, "greet", {"prefix": "Hello"}, {"name": "Ada"}, HttpBinding(_DENIED, transport))
    assert not transport.requests


async def test_sandbox_recursion_budget_rejects_loading(isolated_runtime: PortableConnectorRuntime) -> None:
    source = _source("greeting.py") + "\ndef recurse():\n    return recurse()\nrecurse()\n"

    with pytest.raises(PortableExecutionError, match="Could not load"):
        await isolated_runtime.prepare(source)


@pytest.mark.parametrize("invalid_return", [
    '"private value"',
    "True",
    "False",
    '{"valid": True, "message": None, "field_messages": {}}',
    'ConfigurationCheckResult(valid="yes")',
])
async def test_invalid_check_result_is_sanitized(runtime: PortableConnectorRuntime, invalid_return: str) -> None:
    source = _source("greeting.py").replace("return ConfigurationCheckResult.valid()", f"return {invalid_return}")
    prepared = await runtime.prepare(source)

    with pytest.raises(PortableExecutionError, match=r"^Invalid portable configuration check result$"):
        await runtime.check_configuration(prepared, {"prefix": "Hello"})


@pytest.mark.parametrize(
    "expression",
    ["True", "False", "{'valid': True, 'message': None, 'field_messages': {}}", "ConfigurationCheckResult()"],
)
async def test_mounted_check_export_rejects_non_sdk_results(sandbox: MontyPortableSandbox, expression: str) -> None:
    source = _source("greeting.py").replace("return ConfigurationCheckResult.valid()", f"return {expression}") + """
class ConfigurationCheckResult:
    def __init__(self) -> None:
        self.valid = True
        self.message = None
        self.field_messages = {}
"""
    async with sandbox.open(source, InvocationBindings().sandbox) as session:
        manifest = await session.manifest()
        assert isinstance(manifest, dict)
        result = await session.run_configuration_check(
            manifest["configuration_check_handler_id"], {"configuration": {"prefix": "Hello"}},
        )
        assert result is None


async def test_unexpected_sdk_result_field_fails_the_check(isolated_runtime: PortableConnectorRuntime) -> None:
    source = _source("greeting.py").replace(
        'return ConfigurationCheckResult.valid()',
        'return ConfigurationCheckResult(valid=True, unexpected="hidden detail")',
    )
    prepared = await isolated_runtime.prepare(source)

    with pytest.raises(PortableExecutionError, match=r"^Portable connector execution failed[.]$"):
        await isolated_runtime.check_configuration(prepared, {"prefix": "Hello"})


async def test_check_result_filters_reflected_values_and_unknown_fields(runtime: PortableConnectorRuntime) -> None:
    source = _source("greeting.py").replace(
        'return ConfigurationCheckResult.valid()',
        'return ConfigurationCheckResult.invalid(message="Do not use draft%2Fvalue", '
        'field_messages={"prefix": "Pick a greeting word.", "origin": "Unknown field."})',
    )
    prepared = await runtime.prepare(source)

    result = await runtime.check_configuration(prepared, {"prefix": "draft/value"})

    assert not result.valid
    assert result.message is None
    assert result.field_messages == {"prefix": "Pick a greeting word."}


def _tool_source(body: str, schema: str = '{"type": "string"}') -> str:
    return _source("greeting.py").replace(
        "import ConfigurationCheckResult, Connector", "import ConfigurationCheckResult, Connector, ToolFailure",
    ).replace('output_schema={"type": "string"}', f"output_schema={schema}").replace(
        'return configuration["prefix"] + ", " + name', body,
    )


async def test_typed_failure_bypasses_success_schema(
    runtime: PortableConnectorRuntime, subtests: pytest.Subtests,
) -> None:
    prepared = await runtime.prepare(_tool_source("return ToolFailure(code=name)"))

    for code in PortableFailureCode:
        with subtests.test(code=code.value):
            result = await runtime.invoke_tool(prepared, "greet", {"prefix": "Hello"}, {"name": code.value})
            assert isinstance(result, PortableToolFailure)
            assert result.code is code


async def test_explicit_transport_preserves_only_the_failure_code(
    runtime: PortableConnectorRuntime, transport: RecordingTransport,
) -> None:
    prepared = await runtime.prepare(_tool_source(
        'failure = ToolFailure(code="not_found")\n    failure.message = "private"\n    return failure',
    ))

    result = await runtime.invoke_tool(
        prepared, "greet", {"prefix": "Hello"}, {"name": "Ada"}, HttpBinding(_DENIED, transport),
    )

    assert result == PortableToolFailure(PortableFailureCode.NOT_FOUND)


@pytest.mark.parametrize("payload", [
    ["failure", "not_found"],
    ["success", ["failure", "conflict"]],
    {"error": True, "success": False, "code": "conflict", "message": "domain data"},
    None,
])
async def test_success_json_is_not_reinterpreted(runtime: PortableConnectorRuntime, payload: object) -> None:
    prepared = await runtime.prepare(_tool_source(f"return {payload!r}", "{}"))

    assert await runtime.invoke_tool(prepared, "greet", {"prefix": "Hello"}, {"name": "Ada"}) == payload


@pytest.mark.parametrize("body", [
    'return ToolFailure(code="private")',
    'return ToolFailure(code="not_found", message="private")',
    'failure = ToolFailure(code="conflict")\n    failure.code = "private"\n    return failure',
    'failure = ToolFailure(code="conflict")\n    failure.code = ["private"]\n    return failure',
])
async def test_invalid_tool_failure_is_sanitized(isolated_runtime: PortableConnectorRuntime, body: str) -> None:
    prepared = await isolated_runtime.prepare(_tool_source(body))

    with pytest.raises(PortableExecutionError, match=r"^Portable connector execution failed\.$"):
        await isolated_runtime.invoke_tool(prepared, "greet", {"prefix": "Hello"}, {"name": "Ada"})


@pytest.mark.parametrize("forged", [
    {"failure": "conflict"},
    ("failure", "conflict"),
    ["failure"],
    ["failure", "conflict", "private"],
    ["failure", "private"],
    ["failure", ["conflict"]],
    ["unknown", "private"],
])
async def test_host_rejects_malformed_guest_exports(runtime: PortableConnectorRuntime, forged: object) -> None:
    source = _source("greeting.py") + (
        "\nimport umbod_sdk.connectors._portable_tool_result as results\n"
        f"results._export_tool_result = lambda value: {forged!r}\n"
    )
    prepared = await runtime.prepare(source)

    with pytest.raises(PortableExecutionError, match=r"^Invalid portable tool result$"):
        await runtime.invoke_tool(prepared, "greet", {"prefix": "Hello"}, {"name": "Ada"})


async def test_tool_output_schema_is_enforced(runtime: PortableConnectorRuntime) -> None:
    source = _source("greeting.py").replace('output_schema={"type": "string"}', 'output_schema={"type": "integer"}')
    prepared = await runtime.prepare(source)

    with pytest.raises(PortableOutputError, match=r"^Invalid portable tool output$"):
        await runtime.invoke_tool(prepared, "greet", {"prefix": "Hello"}, {"name": "Ada"})


@pytest.mark.parametrize(
    "title, error",
    [("", "request_contract_mismatch"), ("x" * (1024 * 1024), "limit_exceeded")],
    ids=["schema-mismatch", "body-too-large"],
)
async def test_invalid_post_bodies_are_not_sent(
    runtime: PortableConnectorRuntime, transport: RecordingTransport, title: str, error: str
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    assert await runtime.invoke_tool(prepared, "create", {"project": "42"}, {"title": title}, HttpBinding(_READ, transport)) == {"error": error}
    assert not transport.requests


async def test_path_rejected_before_transport(runtime: PortableConnectorRuntime, transport: RecordingTransport) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    assert await runtime.invoke_tool(prepared, "read", {"project": ".."}, {}, HttpBinding(_READ, transport)) == {"error": "invalid_request"}
    assert not transport.requests


async def test_captured_dispatch_is_closed_after_tool_exit(
    sandbox: MontyPortableSandbox, transport: RecordingTransport,
) -> None:
    captured: list[Callable[[object], Awaitable[object]]] = []

    class CapturingSandbox:
        def open(self, source: str, bindings: SandboxBindings) -> AbstractAsyncContextManager[PortableSession]:
            captured.append(bindings.callback(HTTP_BINDING.kind, HTTP_BINDING.handle))
            return sandbox.open(source, bindings)

    runtime = PortableConnectorRuntime(CapturingSandbox(), _LIMITS, TargetRegistry(http_target(8)))
    prepared = await runtime.prepare(_source("issue_tracker.py"))
    await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, HttpBinding(_DENIED, transport))
    request = {"target": "tracker", "method": "GET", "path": ["projects"], "query": [], "response_mode": "status"}
    assert await captured[-1](request) == {"error": "invocation_closed"}
    assert not transport.requests


@pytest.mark.parametrize(("access", "expected_requests"), [(_READ, 1), (_DENIED, 0)])
async def test_host_call_budget_rejects_extra_requests(
    sandbox: MontyPortableSandbox, transport: RecordingTransport, access: frozenset[str], expected_requests: int,
) -> None:
    source = _source("issue_tracker.py").replace(
        "    return await context.request(",
        '    await context.request_status("tracker", path=["projects"], query=[])\n    return await context.request(',
    )
    runtime = PortableConnectorRuntime(sandbox, PortableExecutionLimits(4), TargetRegistry(http_target(1)))
    prepared = await runtime.prepare(source)
    transport.replies.append(RawHttpResponse(200, b"unused"))

    assert await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, HttpBinding(access, transport)) == {"error": "limit_exceeded"}
    assert len(transport.requests) == expected_requests


async def test_execution_deadline_cancels_pending_transport(isolated_sandbox: MontyPortableSandbox) -> None:
    transport = GatedTransport()
    runtime = PortableConnectorRuntime(isolated_sandbox, PortableExecutionLimits(1), TargetRegistry(http_target(8)))
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    with pytest.raises(PortableExecutionTimeout, match=r"^Portable connector execution timed out$"):
        await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, HttpBinding(_READ, transport))
    assert transport.cancelled["42"].is_set()


async def test_sandbox_timeout_before_execution_deadline_remains_an_execution_error() -> None:
    class UnavailableSandbox:
        def open(self, source: str, bindings: SandboxBindings) -> AbstractAsyncContextManager[PortableSession]:
            raise TimeoutError("private sandbox timeout")

    runtime = PortableConnectorRuntime(UnavailableSandbox(), _LIMITS, TargetRegistry(http_target(8)))

    with pytest.raises(PortableExecutionError, match=r"^Portable connector execution timed out$") as failure:
        await runtime.prepare("unused source")
    assert type(failure.value) is PortableExecutionError


async def test_offline_tool_runs_without_http(runtime: PortableConnectorRuntime, transport: RecordingTransport) -> None:
    prepared = await runtime.prepare(_source("greeting.py"))

    assert prepared.manifest["manifest_version"] == 2
    assert prepared.manifest["http_targets"] == {}
    assert "http_operations" not in prepared.manifest
    assert await runtime.invoke_tool(prepared, "greet", {"prefix": "Hello"}, {"name": "Ada"}, HttpBinding(_DENIED, transport)) == "Hello, Ada"
    assert not transport.requests


async def test_cancelling_one_invocation_only_drains_its_request(isolated_sandbox: MontyPortableSandbox) -> None:
    transport = GatedTransport()
    runtime = PortableConnectorRuntime(isolated_sandbox, _LIMITS, TargetRegistry(http_target(8)))
    prepared = await runtime.prepare(_source("issue_tracker.py"))
    first = create_task(runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, HttpBinding(_READ, transport)))
    second = create_task(runtime.invoke_tool(prepared, "read", {"project": "43"}, {}, HttpBinding(_READ, transport)))
    try:
        for started in transport.started.values():
            await wait_for(started.wait(), timeout=2)
        first.cancel()
        with pytest.raises(CancelledError):
            await first
        assert transport.cancelled["42"].is_set()
        assert not transport.cancelled["43"].is_set()
        transport.release.set()
        assert await second == {"status": 200, "body": {"kind": "json", "value": [7]}}
    finally:
        transport.release.set()
        for task in (first, second):
            if not task.done():
                task.cancel()
                with pytest.raises(CancelledError):
                    await task
