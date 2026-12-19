from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Protocol

from pydantic import JsonValue


if TYPE_CHECKING:
    from .targets.bindings import SandboxBindings


class PortableExecutionError(RuntimeError):
    pass


class PortableOutputError(PortableExecutionError):
    pass


class PortableExecutionTimeout(PortableExecutionError):
    pass


class PortableSession(Protocol):
    async def manifest(self) -> object: ...

    async def run(self, handler_id: str, arguments: dict[str, JsonValue]) -> object: ...

    async def run_configuration_check(
        self, handler_id: str, arguments: dict[str, JsonValue],
    ) -> object: ...


class PortableSandbox(Protocol):
    def open(self, source: str, bindings: SandboxBindings) -> AbstractAsyncContextManager[PortableSession]: ...
