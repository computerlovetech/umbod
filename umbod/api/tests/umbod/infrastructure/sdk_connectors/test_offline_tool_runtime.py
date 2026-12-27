from pathlib import Path

import pytest
from umbod_sdk.connectors.api.http import HttpRequest, RawHttpResponse

from umbod_sdk.connectors.uploaded_file import create_uploaded_file

from umbod.core.connectors.sdk import SdkExecutionError
from umbod.core.connectors.sdk.targets import OFFLINE_HTTP, HttpBinding
from umbod.infrastructure.sdk_connectors.offline import open_sdk_tool_runtime


@pytest.mark.asyncio
async def test_offline_runtime_checks_configuration_and_calls_managed_handlers() -> None:
    source = Path(__file__).with_name("fixtures").joinpath("hallo_world.py").read_text(encoding="utf-8")
    async with open_sdk_tool_runtime() as runtime:
        prepared = await runtime.prepare(source)
        assert (await runtime.check_configuration(prepared, {})).valid
        assert await runtime.invoke_tool(prepared, "hallo_world", {}, {}, OFFLINE_HTTP) == "Hallo, world!"


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [8, 10 * 1024 * 1024 + 1])
async def test_factory_enforces_the_configured_upload_limit(limit: int) -> None:
    source = """
from umbod_sdk.connectors import ConfigurationCheckResult, Connector, UploadedFile
from umbod_sdk.connectors.http import HttpContext

connector = Connector(
    id="upload", name="Upload", description="Upload a file", capability_description="Read file sizes",
    configuration={"type": "object", "properties": {}, "additionalProperties": False},
)

@connector.configuration_check
async def check(*, configuration: dict[str, object], context: HttpContext) -> ConfigurationCheckResult:
    return ConfigurationCheckResult.valid()

@connector.tool(name="size", description="Read size", upload="file")
async def size(*, configuration: dict[str, object], context: HttpContext, file: UploadedFile) -> int:
    return len(file.read())
"""
    data = b"%PDF-" + bytes(limit - 5)
    async with open_sdk_tool_runtime(maximum_uploaded_file_bytes=limit) as runtime:
        prepared = await runtime.prepare(source)
        file = create_uploaded_file("book.pdf", "application/pdf", data)
        assert await runtime.invoke_upload(prepared, "size", {}, file, OFFLINE_HTTP) == limit
        excess = create_uploaded_file("book.pdf", "application/pdf", data + b"x")
        with pytest.raises(SdkExecutionError, match="Invalid SDK upload"):
            await runtime.invoke_upload(prepared, "size", {}, excess, OFFLINE_HTTP)


class RecordingHttpsTransport:
    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []

    async def send(self, request: HttpRequest) -> RawHttpResponse:
        self.requests.append(request)
        return RawHttpResponse(200, b"[42]")


@pytest.mark.asyncio
async def test_monty_use_of_https_transport_is_scoped_to_the_admitted_invocation() -> None:
    source = Path(__file__).with_name("fixtures").joinpath("issue_tracker.py").read_text(encoding="utf-8")
    configuration = {"project": "support"}
    transport = RecordingHttpsTransport()
    binding = HttpBinding(frozenset({"tracker"}), transport, {"tracker": "https://tracker.example"})
    async with open_sdk_tool_runtime() as runtime:
        prepared = await runtime.prepare(source)
        assert not (await runtime.check_configuration(prepared, configuration)).valid
        assert not transport.requests
        result = await runtime.invoke_tool(prepared, "read", configuration, {}, binding)
        assert result == {"status": 200, "body": {"kind": "json", "value": [42]}}
        assert transport.requests == [HttpRequest(
            "tracker", "GET", ("projects", "support", "issues"), (("label", "open"), ("label", "support")), "json",
        )]
        denied = await runtime.invoke_tool(
            prepared, "create", configuration, {"title": "Denied"}, HttpBinding(frozenset(), transport, {}),
        )
        assert denied == {"error": "policy_denied"}
        offline = await runtime.invoke_tool(prepared, "read", configuration, {}, OFFLINE_HTTP)
        assert offline == {"error": "policy_denied"}
        assert len(transport.requests) == 1
