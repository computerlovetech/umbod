from dataclasses import replace
from typing import cast

import pytest
from umbod_sdk.connectors.api.http import HttpPolicyDenied, HttpRequest, RawHttpResponse

from tests.umbod.core.connectors.sdk.conftest import DocumentSandbox
from umbod.core.connectors.sdk import (
    ConnectionTestAuthorization,
    ConnectionTestResult,
    SdkConnectorRuntime,
    SdkExecutionError,
    SdkExecutionLimits,
    PreparedSdkConnector,
)
from umbod.core.connectors.sdk.source import make_source
from umbod.core.connectors.sdk.targets import HttpBinding, TargetRegistry, http_target


pytestmark = pytest.mark.asyncio


class _Transport:
    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []
        self.reply: RawHttpResponse | Exception = RawHttpResponse(200, b"private response")

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        self.requests.append(request)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def transport() -> _Transport:
    return _Transport()


@pytest.fixture
def runtime(sandbox: DocumentSandbox) -> SdkConnectorRuntime:
    sandbox.declaration.update(
        connection_test="health",
        http_targets={"documents": "Document storage.", "archive": "Archive storage."},
        http_operations={
            "health": {"method": "GET", "target": "documents", "path": ["v1", "health"]},
            "other": {"method": "GET", "target": "archive", "path": ["other"]},
        },
    )
    return SdkConnectorRuntime(sandbox, SdkExecutionLimits(2), TargetRegistry(http_target(1)))


def _authorization(connector: PreparedSdkConnector, transport: _Transport) -> ConnectionTestAuthorization:
    return ConnectionTestAuthorization(
        source_sha256=connector.source_sha256,
        manifest_sha256=connector.manifest_sha256,
        operation="health",
        target="documents",
        binding=HttpBinding(frozenset({"documents", "archive"}), transport, {"documents": "https://documents.example", "archive": "https://archive.example"}),
    )


@pytest.mark.parametrize("status", [200, 204, 299])
async def test_explicit_probe_sends_only_one_status_request_without_guest_access(
    runtime: SdkConnectorRuntime, sandbox: DocumentSandbox, transport: _Transport, status: int,
) -> None:
    connector = await runtime.prepare("documents")
    authorization = _authorization(connector, transport)
    transport.reply = RawHttpResponse(status, b"private response")
    connector.manifest["http_operations"]["health"]["path"].append("caller")
    await runtime.check_configuration(connector, {"copies": 1})
    assert not transport.requests
    assert await runtime.test_connection(connector, authorization) is ConnectionTestResult.SUCCESS
    assert transport.requests == [HttpRequest("documents", "GET", ("v1", "health"), (), "status")]
    assert sandbox.calls == ["configuration_check"]


@pytest.mark.parametrize("filename", ["helper.py", "message.txt"])
async def test_probe_authorization_cannot_cross_extra_file_changes(
    runtime: SdkConnectorRuntime, transport: _Transport, filename: str,
) -> None:
    original = await runtime.prepare(make_source("documents", {filename: "old"}))
    updated = await runtime.prepare(make_source("documents", {filename: "new"}))
    approval = _authorization(original, transport)
    assert original.manifest_sha256 == updated.manifest_sha256
    assert await runtime.test_connection(updated, approval) is ConnectionTestResult.FAILED
    assert await runtime.test_connection(replace(original, source=updated.source), approval) is ConnectionTestResult.FAILED
    assert not transport.requests
    assert await runtime.test_connection(original, approval) is ConnectionTestResult.SUCCESS
    assert len(transport.requests) == 1


@pytest.mark.parametrize("pin", ["source_sha256", "manifest_sha256", "target", "operation"])
async def test_each_approval_pin_is_required(
    runtime: SdkConnectorRuntime, transport: _Transport, pin: str,
) -> None:
    connector = await runtime.prepare("documents")
    authorization = replace(_authorization(connector, transport), **{pin: "other"})
    assert await runtime.test_connection(connector, authorization) is ConnectionTestResult.FAILED
    assert not transport.requests


async def test_target_approval_and_probe_approval_are_both_required(
    runtime: SdkConnectorRuntime, transport: _Transport,
) -> None:
    connector = await runtime.prepare("documents")
    approval = _authorization(connector, transport)
    unapproved = replace(approval, binding=HttpBinding(frozenset({"archive"}), transport, {"archive": "https://archive.example"}))
    for authorization in (None, approval.binding, unapproved):
        result = await runtime.test_connection(connector, cast(ConnectionTestAuthorization, authorization))
        assert result is ConnectionTestResult.FAILED
    assert not transport.requests


async def test_reverification_rejects_source_or_manifest_changes_before_sending(
    runtime: SdkConnectorRuntime, transport: _Transport, sandbox: DocumentSandbox,
) -> None:
    connector = await runtime.prepare("documents")
    approval = _authorization(connector, transport)
    changed = replace(connector, source="changed")
    assert await runtime.test_connection(changed, approval) is ConnectionTestResult.FAILED
    corrupt = replace(connector, _manifest_json="invalid")
    assert await runtime.test_connection(corrupt, approval) is ConnectionTestResult.FAILED
    sandbox.declaration["http_operations"]["health"]["path"] = ["different"]
    assert await runtime.test_connection(connector, approval) is ConnectionTestResult.FAILED
    assert not transport.requests


@pytest.mark.parametrize("change", [
    {"method": "POST"}, {"path": ["{person}"]}, {"query_schema": {"type": "object"}},
    {"response_schema": {"type": "string"}}, {"headers": {}},
])
async def test_unsafe_probe_declarations_cannot_be_prepared(
    runtime: SdkConnectorRuntime, sandbox: DocumentSandbox, change: dict[str, object],
) -> None:
    sandbox.declaration["http_operations"]["health"].update(change)
    with pytest.raises(SdkExecutionError, match="Invalid SDK connector manifest"):
        await runtime.prepare("documents")


@pytest.mark.parametrize("reply", [
    HttpPolicyDenied("private policy"), TimeoutError("private timeout"), OSError("private failure"),
    RawHttpResponse(302, b"private redirect"), RawHttpResponse(403, b"private denial"),
    RawHttpResponse(500, b"private failure"), RawHttpResponse(401, b"private credentials"),
    RawHttpResponse(503, b"private outage"),
])
async def test_probe_exposes_only_failure_and_never_retries(
    runtime: SdkConnectorRuntime, transport: _Transport, reply: RawHttpResponse | Exception,
) -> None:
    connector = await runtime.prepare("documents")
    transport.reply = reply
    assert await runtime.test_connection(connector, _authorization(connector, transport)) is ConnectionTestResult.FAILED
    assert len(transport.requests) == 1
