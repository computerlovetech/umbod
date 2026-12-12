from asyncio import CancelledError, Event, create_task, wait_for
from collections import deque
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from pathlib import Path

import pytest
import pytest_asyncio
from pydantic_monty import AsyncMonty
from umbod_sdk.connectors.api.http import HttpPostRequest, HttpRequest, RawHttpResponse

from umbod.core.connectors.portable import (
    PortableConnectorRuntime,
    PortableExecutionError,
    PortableExecutionLimits,
    PortableHttpAccess,
)
from umbod.core.connectors.portable.ports import HttpDispatch, PortableExecutionTimeout, PortableSession
from umbod.infrastructure.portable_connectors import MontyPortableSandbox, portable_sdk_mount


pytestmark = pytest.mark.asyncio

_FIXTURES = Path(__file__).with_name("fixtures")
_ISSUE_PATH = ("projects", "42", "issues")
_DENIED = PortableHttpAccess(frozenset())
_READ = PortableHttpAccess(frozenset({"tracker"}))
_LIMITS = PortableExecutionLimits(deadline_seconds=4, max_http_calls=8)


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


@pytest_asyncio.fixture
async def sandbox() -> AsyncIterator[MontyPortableSandbox]:
    with portable_sdk_mount() as mount:
        async with AsyncMonty(max_processes=2) as pool:
            yield MontyPortableSandbox(pool, mount)


@pytest.fixture
def transport() -> RecordingTransport:
    return RecordingTransport()


@pytest.fixture
def runtime(sandbox: MontyPortableSandbox, transport: RecordingTransport) -> PortableConnectorRuntime:
    return PortableConnectorRuntime(sandbox, transport, _LIMITS)


def _source(name: str) -> str:
    return (_FIXTURES / name).read_text(encoding="utf-8")


async def test_preparation_and_invocation_loading_cannot_send(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    source = _source("issue_tracker.py") + """
from umbod_http_binding import dispatch
assert (await dispatch({"target": "tracker", "method": "GET", "path": ["projects", "42"], "query": [], "response_mode": "status"})) == {"error": "invocation_closed"}
"""
    prepared = await runtime.prepare(source)
    assert prepared.manifest["manifest_version"] == 2
    assert not (await runtime.check_configuration(prepared, {"project": "42"})).valid
    assert not transport.requests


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
    assert await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, _READ) == {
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
    assert await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, _READ) == {"error": "unknown_target"}
    assert not transport.requests


async def test_declared_target_without_host_approval_cannot_send(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    assert await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, _DENIED) == {"error": "policy_denied"}
    assert not transport.requests


async def test_post_without_target_approval_cannot_send(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    assert await runtime.invoke_tool(prepared, "create", {"project": "42"}, {"title": "Fix"}, _DENIED) == {
        "error": "policy_denied",
    }
    assert not transport.requests


async def test_target_approval_allows_post_with_validated_json(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))
    transport.replies.append(RawHttpResponse(201, b"hidden"))

    assert await runtime.invoke_tool(prepared, "create", {"project": "42"}, {"title": "Fix"}, _READ) == {
        "status": 201, "body": {"kind": "no_content"},
    }
    assert transport.requests == [HttpPostRequest("tracker", "POST", _ISSUE_PATH, (), "status", b'{"title":"Fix"}')]


async def test_post_transport_timeout_reports_unknown_without_retry(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))
    transport.replies.append(TimeoutError("upstream diagnostic"))

    assert await runtime.invoke_tool(prepared, "create", {"project": "42"}, {"title": "Fix"}, _READ) == {
        "error": "outcome_unknown",
    }
    assert len(transport.requests) == 1


async def test_invalid_upstream_json_is_not_exposed(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))
    transport.replies.append(RawHttpResponse(200, b'["private value"]'))

    assert await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, _READ) == {
        "error": "response_contract_mismatch",
    }


async def test_invalid_invocation_is_rejected_before_transport(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    with pytest.raises(PortableExecutionError, match="Invalid portable configuration"):
        await runtime.check_configuration(prepared, {})
    with pytest.raises(PortableExecutionError, match="Invalid portable tool arguments"):
        await runtime.invoke_tool(prepared, "read", {"project": "42"}, {"context": "override"}, _READ)
    with pytest.raises(PortableExecutionError, match="Unknown portable connector operation"):
        await runtime.invoke_tool(prepared, "missing", {"project": "42"}, {}, _READ)
    assert not transport.requests


async def test_preparation_rejects_non_manifest(runtime: PortableConnectorRuntime, transport: RecordingTransport) -> None:
    with pytest.raises(PortableExecutionError, match="Invalid portable connector manifest"):
        await runtime.prepare(_source("greeting.py") + "\nconnector.manifest = lambda: {'manifest_version': True}")
    assert not transport.requests


async def test_runtime_rejects_different_source_even_with_the_same_manifest(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    prepared = await runtime.prepare(_source("greeting.py"))
    different = replace(prepared, source=prepared.source.replace(' + ", " + ', ' + "! " + '))

    with pytest.raises(PortableExecutionError, match="source changed"):
        await runtime.invoke_tool(different, "greet", {"prefix": "Hello"}, {"name": "Ada"}, _DENIED)
    assert not transport.requests


async def test_sandbox_recursion_budget_rejects_loading(
    runtime: PortableConnectorRuntime, transport: RecordingTransport
) -> None:
    source = _source("greeting.py") + "\ndef recurse():\n    return recurse()\nrecurse()\n"

    with pytest.raises(PortableExecutionError, match="Could not load"):
        await runtime.prepare(source)
    assert not transport.requests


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


async def test_unexpected_sdk_result_field_fails_the_check(runtime: PortableConnectorRuntime) -> None:
    source = _source("greeting.py").replace(
        'return ConfigurationCheckResult.valid()',
        'return ConfigurationCheckResult(valid=True, unexpected="hidden detail")',
    )
    prepared = await runtime.prepare(source)

    with pytest.raises(PortableExecutionError, match=r"^Portable connector execution failed[.]$"):
        await runtime.check_configuration(prepared, {"prefix": "Hello"})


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


async def test_tool_output_schema_is_enforced(runtime: PortableConnectorRuntime) -> None:
    source = _source("greeting.py").replace('output_schema={"type": "string"}', 'output_schema={"type": "integer"}')
    prepared = await runtime.prepare(source)

    with pytest.raises(PortableExecutionError, match=r"^Invalid portable tool output$"):
        await runtime.invoke_tool(prepared, "greet", {"prefix": "Hello"}, {"name": "Ada"}, _DENIED)


@pytest.mark.parametrize(
    "title, error",
    [("", "request_contract_mismatch"), ("x" * (1024 * 1024), "limit_exceeded")],
    ids=["schema-mismatch", "body-too-large"],
)
async def test_invalid_post_bodies_are_not_sent(
    runtime: PortableConnectorRuntime, transport: RecordingTransport, title: str, error: str
) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    assert await runtime.invoke_tool(prepared, "create", {"project": "42"}, {"title": title}, _READ) == {"error": error}
    assert not transport.requests


async def test_path_rejected_before_transport(runtime: PortableConnectorRuntime, transport: RecordingTransport) -> None:
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    assert await runtime.invoke_tool(prepared, "read", {"project": ".."}, {}, _READ) == {"error": "invalid_request"}
    assert not transport.requests


async def test_host_call_budget_rejects_extra_requests(
    sandbox: MontyPortableSandbox, transport: RecordingTransport
) -> None:
    source = _source("issue_tracker.py").replace(
        "    return await context.request(",
        '    await context.request_status("tracker", path=["projects"], query=[])\n    return await context.request(',
    )
    runtime = PortableConnectorRuntime(sandbox, transport, PortableExecutionLimits(4, 1))
    prepared = await runtime.prepare(source)
    transport.replies.append(RawHttpResponse(200, b"unused"))

    assert await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, _READ) == {"error": "limit_exceeded"}
    assert len(transport.requests) == 1


async def test_execution_deadline_cancels_pending_transport(sandbox: MontyPortableSandbox) -> None:
    transport = GatedTransport()
    runtime = PortableConnectorRuntime(sandbox, transport, PortableExecutionLimits(1, 8))
    prepared = await runtime.prepare(_source("issue_tracker.py"))

    with pytest.raises(PortableExecutionTimeout, match=r"^Portable connector execution timed out$"):
        await runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, _READ)
    assert transport.cancelled["42"].is_set()


async def test_sandbox_timeout_before_execution_deadline_remains_an_execution_error(transport: RecordingTransport) -> None:
    class UnavailableSandbox:
        def open(self, source: str, dispatch: HttpDispatch) -> AbstractAsyncContextManager[PortableSession]:
            raise TimeoutError("private sandbox timeout")

    runtime = PortableConnectorRuntime(UnavailableSandbox(), transport, _LIMITS)

    with pytest.raises(PortableExecutionError, match=r"^Portable connector execution timed out$") as failure:
        await runtime.prepare("unused source")
    assert type(failure.value) is PortableExecutionError


async def test_offline_tool_runs_without_http(runtime: PortableConnectorRuntime, transport: RecordingTransport) -> None:
    prepared = await runtime.prepare(_source("greeting.py"))

    assert prepared.manifest["manifest_version"] == 2
    assert prepared.manifest["http_targets"] == {}
    assert await runtime.invoke_tool(prepared, "greet", {"prefix": "Hello"}, {"name": "Ada"}, _DENIED) == "Hello, Ada"
    assert not transport.requests


async def test_cancelling_one_invocation_only_drains_its_request(sandbox: MontyPortableSandbox) -> None:
    transport = GatedTransport()
    runtime = PortableConnectorRuntime(sandbox, transport, _LIMITS)
    prepared = await runtime.prepare(_source("issue_tracker.py"))
    first = create_task(runtime.invoke_tool(prepared, "read", {"project": "42"}, {}, _READ))
    second = create_task(runtime.invoke_tool(prepared, "read", {"project": "43"}, {}, _READ))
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
