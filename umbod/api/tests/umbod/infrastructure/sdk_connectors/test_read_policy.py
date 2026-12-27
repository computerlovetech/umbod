from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from umbod_sdk.connectors.api.http import HttpRequest, RawHttpResponse

from umbod.core.connectors.sdk import SdkConnectorRuntime, SdkManifest, PreparedSdkConnector
from umbod.core.connectors.sdk.source import make_source
from umbod.core.connectors.sdk.targets import HttpBinding, HttpDispatch, TargetBinding, TargetCall
from umbod.core.connectors.sdk.targets.http import HttpTargetInvocation
from umbod.core.connectors.sdk.targets.read_policy import ReadOperation, restrict_read_bindings
from umbod.infrastructure.sdk_connectors.offline import open_sdk_tool_runtime


pytestmark = pytest.mark.asyncio(loop_scope="module")
_ORIGIN = "https://books.example"
_HELPER = """
async def request(context: object, action: str) -> str:
    if action == "raw":
        response = await context.request_status("books", path=["titles"], query=[])
    elif action == "body":
        response = await context.call("titles", path={}, query={}, json_body={})
    elif action == "path":
        response = await context.call("titles", path={"title": "other"}, query={})
    else:
        response = await context.call(action, path={}, query={})
    if "error" in response:
        return response["error"]
    return str(response["status"])
"""
_ENTRY = """
from umbod_sdk.connectors import ConfigurationCheckResult, Connector
from umbod_sdk.connectors.http import HttpContext

empty = {"type": "object", "properties": {}, "additionalProperties": False}
inputs = {"type": "object", "properties": {"action": {"type": "string"}}, "required": ["action"], "additionalProperties": False}
connector = Connector(
    id="library", name="Library", description="Library.", capability_description="Manage books.",
    configuration=empty, http_targets={"books": "Book inventory."},
    http_operations={
        "titles": {"method": "GET", "target": "books", "path": ["titles"]},
        "unreviewed": {"method": "GET", "target": "books", "path": ["titles"]},
        "remove": {"method": "DELETE", "target": "books", "path": ["titles"]},
    },
)

@connector.configuration_check
async def check(*, configuration: dict[str, object], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()

@connector.prompt(name="view", description="View titles.", input_schema=inputs)
async def view(*, configuration: dict[str, object], context: HttpContext, action: str) -> str:
    from helper import request
    return await request(context, action)

@connector.resource("docs://library/{action}", name="books", description="Read titles.", input_schema=inputs)
async def books(*, configuration: dict[str, object], context: HttpContext, action: str) -> str:
    from helper import request
    return await request(context, action)

@connector.tool(name="remove", description="Remove titles.", input_schema=empty)
async def remove(*, configuration: dict[str, object], context: HttpContext) -> str:
    from helper import request
    return await request(context, "remove")
"""


class RecordingTransport:
    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []
        self.status = 200

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        self.requests.append(request)
        return RawHttpResponse(self.status, b"")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def runtime() -> AsyncIterator[SdkConnectorRuntime]:
    async with open_sdk_tool_runtime() as instance:
        yield instance


@pytest_asyncio.fixture(loop_scope="module")
async def prepared(runtime: SdkConnectorRuntime) -> PreparedSdkConnector:
    return await runtime.prepare(make_source(_ENTRY, {"helper.py": _HELPER}))


@pytest.fixture
def transport() -> RecordingTransport:
    return RecordingTransport()


@pytest.fixture
def binding(transport: RecordingTransport) -> TargetBinding:
    http = HttpBinding(frozenset({"books"}), transport, {"books": _ORIGIN})

    def checked(manifest: SdkManifest) -> TargetCall[HttpTargetInvocation, HttpDispatch]:
        return http(manifest)

    return checked


@pytest.fixture
def reads(binding: TargetBinding, prepared: PreparedSdkConnector) -> tuple[TargetBinding, ...]:
    policy = frozenset(
        ReadOperation(source_sha256=prepared.source_sha256, target_id="books", operation_id=name, origin=_ORIGIN)
        for name in ("titles", "remove")
    )
    return restrict_read_bindings((binding,), prepared, policy)


async def test_shared_helper_uses_exact_read_operations_and_preserves_tool_writes(
    runtime: SdkConnectorRuntime, prepared: PreparedSdkConnector, binding: TargetBinding,
    reads: tuple[TargetBinding, ...], transport: RecordingTransport,
) -> None:
    assert await runtime.render_prompt(prepared, "view", {}, {"action": "titles"}, *reads) == "200"
    assert await runtime.read_resource(prepared, "docs://library/titles", {}, *reads) == "200"
    assert await runtime.invoke_tool(prepared, "remove", {}, {}, binding) == "200"
    assert transport.requests == [
        HttpRequest("books", method, ("titles",), (), "status") for method in ("GET", "GET", "DELETE")
    ]


@pytest.mark.parametrize("action,expected", [
    ("raw", "policy_denied"), ("remove", "policy_denied"), ("missing", "policy_denied"),
    ("unreviewed", "policy_denied"), ("body", "invalid_request"), ("path", "invalid_request"),
])
async def test_helper_cannot_widen_prompt_or_resource_access(
    runtime: SdkConnectorRuntime, prepared: PreparedSdkConnector, reads: tuple[TargetBinding, ...],
    transport: RecordingTransport, action: str, expected: str,
) -> None:
    assert await runtime.render_prompt(prepared, "view", {}, {"action": action}, *reads) == expected
    assert await runtime.read_resource(prepared, f"docs://library/{action}", {}, *reads) == expected
    assert not transport.requests


async def test_read_does_not_follow_redirects(
    runtime: SdkConnectorRuntime, prepared: PreparedSdkConnector, reads: tuple[TargetBinding, ...],
    transport: RecordingTransport,
) -> None:
    transport.status = 302
    assert await runtime.read_resource(prepared, "docs://library/titles", {}, *reads) == "redirect_disallowed"
    assert len(transport.requests) == 1


async def test_read_grant_cannot_be_reused_after_helper_changes(
    runtime: SdkConnectorRuntime, prepared: PreparedSdkConnector, reads: tuple[TargetBinding, ...],
    transport: RecordingTransport,
) -> None:
    changed = await runtime.prepare(make_source(_ENTRY, {"helper.py": _HELPER + "\n"}))
    assert changed.manifest == prepared.manifest
    assert await runtime.read_resource(changed, "docs://library/titles", {}, *reads) == "policy_denied"
    assert not transport.requests


@pytest.mark.parametrize("change", [
    {"source_sha256": "0" * 64}, {"target_id": "archive"}, {"operation_id": "another"},
    {"origin": "https://archive.example"},
])
async def test_every_read_approval_pin_is_required(
    runtime: SdkConnectorRuntime, prepared: PreparedSdkConnector, binding: TargetBinding,
    transport: RecordingTransport, change: dict[str, str],
) -> None:
    approval = ReadOperation.model_validate({
        "source_sha256": prepared.source_sha256, "target_id": "books", "operation_id": "titles", "origin": _ORIGIN,
        **change,
    })
    reads = restrict_read_bindings((binding,), prepared, frozenset({approval}))
    assert await runtime.read_resource(prepared, "docs://library/titles", {}, *reads) == "policy_denied"
    assert not transport.requests


@pytest.mark.parametrize("targets,origins", [
    (frozenset(), {"books": _ORIGIN}),
    (frozenset({"books"}), {}),
    (frozenset({"books"}), {"books": "https://archive.example"}),
])
async def test_approval_requires_matching_bound_origin_and_target(
    runtime: SdkConnectorRuntime, prepared: PreparedSdkConnector, transport: RecordingTransport,
    targets: frozenset[str], origins: dict[str, str],
) -> None:
    binding = HttpBinding(targets, transport, origins)
    approval = ReadOperation(source_sha256=prepared.source_sha256, target_id="books", operation_id="titles", origin=_ORIGIN)
    reads = restrict_read_bindings((binding,), prepared, frozenset({approval}))
    assert await runtime.read_resource(prepared, "docs://library/titles", {}, *reads) == "policy_denied"
    assert not transport.requests


async def test_raw_only_connector_cannot_fall_back_to_tool_authority(
    runtime: SdkConnectorRuntime, binding: TargetBinding, transport: RecordingTransport,
) -> None:
    entry = _ENTRY.partition("    http_operations=")[0] + ")\n" + _ENTRY.partition("    },\n)")[2]
    prepared = await runtime.prepare(make_source(entry, {"helper.py": _HELPER}))
    approval = ReadOperation(source_sha256=prepared.source_sha256, target_id="books", operation_id="titles", origin=_ORIGIN)
    for bindings in ((binding,), restrict_read_bindings((binding,), prepared, frozenset({approval})),
                     restrict_read_bindings((binding,), prepared, frozenset())):
        assert await runtime.read_resource(prepared, "docs://library/raw", {}, *bindings) == "policy_denied"
    assert not transport.requests
