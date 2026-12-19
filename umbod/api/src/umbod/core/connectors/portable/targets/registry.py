from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Generic, TypeVar

from umbod_sdk.connectors.api.targets import TargetKindId

from ..ports import PortableExecutionError
from .ports import TargetStrategy


InvocationT = TypeVar("InvocationT")
DispatchT = TypeVar("DispatchT")


@dataclass(frozen=True, eq=False)
class TargetKind(Generic[InvocationT, DispatchT]):
    kind_id: TargetKindId
    invocation_type: type[InvocationT]


@dataclass(frozen=True)
class TargetRegistration[Invocation, Dispatch]:
    kind: TargetKind[Invocation, Dispatch]
    strategy: TargetStrategy[Invocation, Dispatch]


class TargetRegistry:
    def __init__(self, *registrations: TargetRegistration[Any, Any]) -> None:
        entries = {entry.kind.kind_id: entry for entry in registrations}
        if len(entries) != len(registrations):
            raise ValueError("Duplicate portable target kind")
        self._entries = MappingProxyType(entries)

    def open[Invocation, Dispatch](
        self, kind: TargetKind[Invocation, Dispatch], invocation: Invocation,
    ) -> AbstractAsyncContextManager[Dispatch]:
        entry = self._entries.get(kind.kind_id)
        if entry is None or entry.kind is not kind or type(invocation) is not kind.invocation_type:
            raise PortableExecutionError("Unsupported portable target invocation")
        return entry.strategy.open(invocation)
