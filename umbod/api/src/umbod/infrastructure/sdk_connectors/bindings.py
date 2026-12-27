from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic_monty import ExternalModule

from umbod.core.connectors.sdk.ports import SdkExecutionError
from umbod.core.connectors.sdk.targets import HTTP, HttpDispatch, SandboxBindings, TargetKind

from .handler_signatures import Declarations, EntrySource, declarations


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
            raise SdkExecutionError("Unsupported sandbox target")
        return {
            entry.module: ExternalModule({"dispatch": bindings.callback(entry.kind, entry.handle)})
            for entry in self._entries
        }


async def _http(dispatch: HttpDispatch, request: object) -> object:
    return await dispatch(request)


HTTP_BINDING = MontyBinding(HTTP, "umbod_http_binding", _http)
SDK_BINDINGS = MontyBindings(HTTP_BINDING)
SDK_BOOTSTRAP = """import umbod_sdk.connectors.http
from umbod_sdk.connectors import Connector as _umbod_class, _snapshot as _umbod_snapshot
from umbod_sdk.connectors import _projection as _umbod_projection
_umbod_export = _umbod_projection.export_manifest
_umbod_options = _umbod_projection.tool_options
_umbod_manifest_method = _umbod_class.manifest
_umbod_lookup = _umbod_class._handler
_umbod_locals = locals
_umbod_type = type
_umbod_len = len
_umbod_zip = zip
def _umbod_capture_scope() -> tuple:
    originals = []
    def capture(function: object) -> object:
        originals.append(function)
        return function
    def matches(index: int, function: object) -> bool:
        return originals[index] is function
    def count() -> int:
        return _umbod_len(originals)
    return capture, matches, count
_umbod_capture, _umbod_matches, _umbod_count = _umbod_capture_scope()
async def _umbod_probe() -> None:
    return None
_umbod_probe_result = _umbod_probe()
_umbod_coroutine = _umbod_type(_umbod_probe_result)
await _umbod_probe_result
"""
_TOOL_OPTIONS = """if _umbod_type(connector) is not _umbod_class:
    raise ValueError("Invalid connector")
[_umbod_tool.options for _umbod_tool in connector._tools]
"""
_SDK_EXPORT_MANIFEST = """_umbod_connector = _umbod_snapshot(connector, _umbod_tools)
_umbod_manifest = _umbod_manifest_method(_umbod_connector)
_umbod_scope = _umbod_locals()
_umbod_handlers = {}
for _umbod_kind, _umbod_names in _umbod_declared.items():
    if _umbod_kind == "configuration_check":
        _umbod_ids = ["configuration_check"]
    else:
        _umbod_ids = [record["handler_id"] for record in _umbod_manifest.get(_umbod_kind + "s", [])]
    if _umbod_len(_umbod_ids) != _umbod_len(_umbod_names):
        raise ValueError("Invalid declaration count")
    for _umbod_id, (_umbod_name, _umbod_index) in _umbod_zip(_umbod_ids, _umbod_names):
        _umbod_function = _umbod_lookup(_umbod_connector, _umbod_id)
        if not _umbod_matches(_umbod_index, _umbod_function) or _umbod_scope[_umbod_name] is not _umbod_function:
            raise ValueError("Replaced SDK handler")
        _umbod_handlers[_umbod_id] = _umbod_function
if _umbod_count() != _umbod_len(_umbod_handlers):
    raise ValueError("Invalid registration count")
_umbod_manifest if _umbod_export is _umbod_projection.export_manifest and _umbod_options is _umbod_projection.tool_options else None
"""
SDK_INVOKE = """if _umbod_context:
    from umbod_http_binding import dispatch as _umbod_dispatch
    from umbod_sdk.connectors.http import HttpContext as _umbod_http_context
    _umbod_arguments["context"] = _umbod_http_context(dispatch=_umbod_dispatch)
_umbod_result = _umbod_handlers[_umbod_handler_id](**_umbod_arguments)
if _umbod_type(_umbod_result) is _umbod_coroutine:
    _umbod_result = await _umbod_result
"""


async def export_manifest(
    feed: Callable[[str, dict[str, object]], Awaitable[object]], source: EntrySource,
) -> tuple[object, Declarations]:
    options = await feed(_TOOL_OPTIONS, {})
    declared = declarations(source.tree)
    raw = await feed(_SDK_EXPORT_MANIFEST, {"_umbod_tools": declared.tools(options), "_umbod_declared": declared.bindings()})
    return raw, declared
