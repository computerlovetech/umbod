from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Protocol

from pydantic import JsonValue
from umbod_sdk.connectors.uploaded_file import UploadedFile


if TYPE_CHECKING:
    from .source import ConnectorSource
    from .targets.bindings import SandboxBindings


class SdkExecutionError(RuntimeError):
    pass


class SdkOutputError(SdkExecutionError):
    pass


class SdkExecutionTimeout(SdkExecutionError):
    pass


class SdkSession(Protocol):
    async def manifest(self) -> object: ...

    async def run(self, handler_id: str, arguments: dict[str, JsonValue]) -> object: ...

    async def run_upload(
        self, handler_id: str, arguments: dict[str, JsonValue], parameter: str, file: UploadedFile,
    ) -> object: ...

    async def run_configuration_check(
        self, handler_id: str, arguments: dict[str, JsonValue],
    ) -> object: ...


class SdkSandbox(Protocol):
    def open(self, source: ConnectorSource, bindings: SandboxBindings) -> AbstractAsyncContextManager[SdkSession]: ...
