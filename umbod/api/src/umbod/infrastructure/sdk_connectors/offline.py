from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TypedDict, Unpack

from pydantic_monty import AsyncMonty

from umbod.core.connectors.sdk import SdkConnectorRuntime, SdkExecutionLimits
from umbod.core.connectors.sdk.targets import TargetRegistry, http_target

from .bindings import SDK_BINDINGS
from .sandbox import MontySdkSandbox, sdk_mount


class _RuntimeOptions(TypedDict, total=False):
    maximum_uploaded_file_bytes: int


@asynccontextmanager
async def open_sdk_tool_runtime(**options: Unpack[_RuntimeOptions]) -> AsyncIterator[SdkConnectorRuntime]:
    with sdk_mount() as mount:
        async with AsyncMonty(max_processes=2) as pool:
            yield SdkConnectorRuntime(
                MontySdkSandbox(pool, mount, SDK_BINDINGS),
                SdkExecutionLimits(deadline_seconds=5),
                TargetRegistry(http_target(max_calls=5)),
                **options,
            )
