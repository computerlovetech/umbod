from asyncio import Lock
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from enum import Enum, auto

from pydantic import JsonValue

from umbod.core.connectors.portable import PortableConnectorRuntime
from umbod.core.connectors.portable.contracts import PortableHttpAccess, PreparedPortableConnector
from umbod.infrastructure import open_portable_tool_runtime


class _RuntimeStartup(Enum):
    NOT_STARTED = auto()


class AdminPortableRuntime:
    def __init__(self, resources: AsyncExitStack) -> None:
        self._resources = resources
        self._startup = Lock()
        self._runtime_instance: PortableConnectorRuntime | _RuntimeStartup = _RuntimeStartup.NOT_STARTED

    async def prepare(self, source: str) -> PreparedPortableConnector:
        runtime = await self._runtime()
        return await runtime.prepare(source)

    async def check_configuration(
        self, connector: PreparedPortableConnector, configuration: dict[str, JsonValue], access: PortableHttpAccess,
    ) -> bool:
        runtime = await self._runtime()
        return await runtime.check_configuration(connector, configuration, access)

    async def _runtime(self) -> PortableConnectorRuntime:
        async with self._startup:
            if isinstance(self._runtime_instance, _RuntimeStartup):
                self._runtime_instance = await self._resources.enter_async_context(open_portable_tool_runtime())
            return self._runtime_instance


@asynccontextmanager
async def open_admin_portable_runtime() -> AsyncIterator[AdminPortableRuntime]:
    async with AsyncExitStack() as resources:
        yield AdminPortableRuntime(resources)
