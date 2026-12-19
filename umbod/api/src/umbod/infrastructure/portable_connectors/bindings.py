from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic_monty import ExternalModule

from umbod.core.connectors.portable.ports import PortableExecutionError
from umbod.core.connectors.portable.targets import HTTP, HttpDispatch, SandboxBindings, TargetKind


@dataclass(frozen=True, slots=True)
class MontyBinding[Invocation, Dispatch]:
    kind: TargetKind[Invocation, Dispatch]
    module: str
    handle: Callable[[Dispatch, object], Awaitable[object]]


class MontyBindings:
    def __init__(self, *entries: MontyBinding[Any, Any]) -> None:
        self._kinds = frozenset(entry.kind for entry in entries)
        if len({kind.kind_id for kind in self._kinds}) != len(entries):
            raise ValueError("Duplicate Monty target kind")
        if len({entry.module for entry in entries}) != len(entries):
            raise ValueError("Duplicate Monty binding module")
        self._entries = entries

    def modules(self, bindings: SandboxBindings) -> dict[str, ExternalModule]:
        if not bindings.kinds <= self._kinds:
            raise PortableExecutionError("Unsupported sandbox target")
        return {
            entry.module: ExternalModule({"dispatch": bindings.callback(entry.kind, entry.handle)})
            for entry in self._entries
        }


async def _http(dispatch: HttpDispatch, request: object) -> object:
    return await dispatch(request)


HTTP_BINDING = MontyBinding(HTTP, "umbod_http_binding", _http)
PORTABLE_BINDINGS = MontyBindings(HTTP_BINDING)
SDK_V2_INVOKE = (
    "from umbod_http_binding import dispatch as _umbod_dispatch\n"
    "from umbod_sdk.connectors.http import HttpContext as _UmbodHttpContext\n"
    "_umbod_result = await connector._handler(_umbod_handler_id)(context=_UmbodHttpContext(dispatch=_umbod_dispatch), **_umbod_arguments)\n"
)
