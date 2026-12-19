from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from ..contracts import PortableManifest
from ..ports import PortableExecutionError
from .registry import TargetKind, TargetRegistry


@dataclass(frozen=True, slots=True)
class TargetCall[Invocation, Dispatch]:
    kind: TargetKind[Invocation, Dispatch]
    invocation: Invocation = field(repr=False)


type TargetBinding = Callable[[PortableManifest], TargetCall[Any, Any]]


@dataclass(frozen=True, slots=True)
class SandboxBindings:
    kinds: frozenset[TargetKind[Any, Any]]
    _active: Mapping[TargetKind[Any, Any], Any] = field(repr=False)

    def callback[Invocation, Dispatch](
        self, kind: TargetKind[Invocation, Dispatch], handle: Callable[[Dispatch, object], Awaitable[object]],
    ) -> Callable[[object], Awaitable[object]]:
        async def dispatch(request: object) -> object:
            if kind not in self._active:
                return {"error": "invocation_closed"}
            return await handle(self._active[kind], request)

        return dispatch


class InvocationBindings:
    def __init__(self, *calls: TargetCall[Any, Any]) -> None:
        kinds = frozenset(call.kind for call in calls)
        if len({kind.kind_id for kind in kinds}) != len(calls):
            raise PortableExecutionError("Duplicate sandbox target")
        self._pending = calls
        self._consumed = False
        self._active: dict[TargetKind[Any, Any], Any] = {}
        self.sandbox = SandboxBindings(kinds, MappingProxyType(self._active))

    @asynccontextmanager
    async def activate(self, registry: TargetRegistry) -> AsyncIterator[None]:
        if self._consumed:
            raise PortableExecutionError("Sandbox bindings cannot be activated")
        self._consumed = True
        calls, self._pending = self._pending, ()
        async with AsyncExitStack() as stack:
            opened = {
                call.kind: await stack.enter_async_context(registry.open(call.kind, call.invocation))
                for call in calls
            }
            self._active.update(opened)
            try:
                yield
            finally:
                self._active.clear()
