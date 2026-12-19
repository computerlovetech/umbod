from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from pydantic_monty import AsyncMonty

from umbod.core.connectors.portable import PortableConnectorRuntime, PortableExecutionLimits
from umbod.core.connectors.portable.targets import TargetRegistry, http_target

from .bindings import PORTABLE_BINDINGS
from .sandbox import MontyPortableSandbox, portable_sdk_mount


@asynccontextmanager
async def open_portable_tool_runtime() -> AsyncIterator[PortableConnectorRuntime]:
    with portable_sdk_mount() as mount:
        async with AsyncMonty(max_processes=2) as pool:
            yield PortableConnectorRuntime(
                MontyPortableSandbox(pool, mount, PORTABLE_BINDINGS),
                PortableExecutionLimits(deadline_seconds=5),
                TargetRegistry(http_target(max_calls=5)),
            )
