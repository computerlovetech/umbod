from pathlib import Path

import pytest

from umbod.core.connectors.portable import PortableHttpAccess
from umbod.infrastructure.portable_connectors.offline import open_portable_tool_runtime


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.asyncio
async def test_offline_runtime_checks_configuration_and_calls_managed_handlers(asynchronous: bool) -> None:
    source = Path(__file__).with_name("fixtures").joinpath("hallo_world.py").read_text(encoding="utf-8")
    if asynchronous:
        source = source.replace("\ndef ", "\nasync def ")
    access = PortableHttpAccess(frozenset(), frozenset())
    async with open_portable_tool_runtime() as runtime:
        prepared = await runtime.prepare(source)
        assert await runtime.check_configuration(prepared, {}, access)
        assert await runtime.invoke_tool(prepared, "hallo_world", {}, {}, access) == "Hallo, world!"
