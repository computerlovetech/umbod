from pathlib import Path

import pytest
from umbod_sdk.connectors.api.http import HttpRequest, RawHttpResponse

from umbod.core.connectors.portable import PortableHttpAccess
from umbod.infrastructure.portable_connectors.offline import open_portable_tool_runtime


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.asyncio
async def test_offline_runtime_checks_configuration_and_calls_managed_handlers(asynchronous: bool) -> None:
    source = Path(__file__).with_name("fixtures").joinpath("hallo_world.py").read_text(encoding="utf-8")
    if asynchronous:
        source = source.replace("\ndef ", "\nasync def ")
    access = PortableHttpAccess(frozenset())
    async with open_portable_tool_runtime() as runtime:
        prepared = await runtime.prepare(source)
        assert (await runtime.check_configuration(prepared, {})).valid
        assert await runtime.invoke_tool(prepared, "hallo_world", {}, {}, access) == "Hallo, world!"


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
    no_access = PortableHttpAccess(frozenset())
    access = PortableHttpAccess(frozenset({"tracker"}))
    transport = RecordingHttpsTransport()
    async with open_portable_tool_runtime() as runtime:
        prepared = await runtime.prepare(source)
        assert not (await runtime.check_configuration(prepared, configuration)).valid
        assert not transport.requests
        result = await runtime.invoke_tool_with_transport(prepared, "read", configuration, {}, access, transport)
        assert result == {"status": 200, "body": {"kind": "json", "value": [42]}}
        assert transport.requests == [HttpRequest(
            "tracker", "GET", ("projects", "support", "issues"), (("label", "open"), ("label", "support")), "json",
        )]
        denied = await runtime.invoke_tool_with_transport(
            prepared, "create", configuration, {"title": "Denied"}, no_access, transport,
        )
        assert denied == {"error": "policy_denied"}
        offline = await runtime.invoke_tool(prepared, "read", configuration, {}, no_access)
        assert offline == {"error": "policy_denied"}
        assert len(transport.requests) == 1
