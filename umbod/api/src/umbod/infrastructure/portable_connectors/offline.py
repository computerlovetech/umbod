from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from pydantic_monty import AsyncMonty
from umbod_sdk.connectors.api.http import HttpRequest, RawHttpResponse

from umbod.core.connectors.portable import PortableConnectorRuntime, PortableExecutionError, PortableExecutionLimits
from umbod.core.connectors.portable.targets import HTTP_TARGET, TargetRegistry

from .bindings import PORTABLE_BINDINGS
from .sandbox import MontyPortableSandbox, portable_sdk_mount


class DeniedPortableHttpTransport:
    async def send(self, request: HttpRequest) -> RawHttpResponse:
        del request
        raise PortableExecutionError("Managed portable tools have no HTTP access")


@asynccontextmanager
async def open_portable_tool_runtime() -> AsyncIterator[PortableConnectorRuntime]:
    with portable_sdk_mount() as mount:
        async with AsyncMonty(max_processes=2) as pool:
            yield PortableConnectorRuntime(
                MontyPortableSandbox(pool, mount, PORTABLE_BINDINGS),
                DeniedPortableHttpTransport(),
                PortableExecutionLimits(deadline_seconds=5, max_http_calls=5),
                TargetRegistry(HTTP_TARGET),
            )
