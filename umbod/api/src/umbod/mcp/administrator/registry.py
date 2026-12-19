from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from functools import reduce
from inspect import iscoroutinefunction, signature
from operator import or_
from types import MappingProxyType, UnionType
from typing import Annotated, Any, Literal, get_args, get_origin, get_type_hints

from mcp.types import InputRequiredResult
from pydantic import Field

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.mcp.connector_setup_contracts import is_setup_operation
from umbod.proxies import Model

from .envelopes import OperationResult
from .services import AdministratorServices


class Interaction(StrEnum):
    READ = "read"
    REVERSIBLE = "reversible"
    CONFIRM = "confirm"


type ToolName = Literal["admin_discover", "admin_inspect", "admin_apply"]
type Handler[Request: Model, Payload] = Callable[
    [AdministratorServices, AdministratorPrincipal, Request], Awaitable[Payload]
]


@dataclass(frozen=True, slots=True)
class Operation:
    tool: ToolName
    name: str
    request: type[Model]
    response: type[OperationResult]
    handler: Handler[Any, Any]
    guidance: str
    interaction: Interaction
    recovery: str

    @property
    def description(self) -> str:
        return f"{self.name}: {self.guidance}"

    async def execute(
        self, services: AdministratorServices, principal: AdministratorPrincipal, request: Model,
    ) -> OperationResult | InputRequiredResult:
        payload = await self.handler(services, principal, request)
        if isinstance(payload, InputRequiredResult):
            if self.interaction != Interaction.CONFIRM:
                raise TypeError("Unexpected administrator interaction")
            return payload
        return self.response(operation=self.name, result=payload)


def _operation[Request: Model, Payload](
    tool: ToolName, handler: Handler[Request, Payload], guidance: str, interaction: Interaction, recovery: str,
) -> Operation:
    if not iscoroutinefunction(handler) or not guidance.strip():
        raise TypeError("Administrator operations require an async handler and discovery guidance")
    hints = get_type_hints(handler, include_extras=True)
    _, _, request_parameter = signature(handler).parameters
    request = hints[request_parameter]
    tag = request.model_fields["operation"].annotation
    names = get_args(tag)
    if get_origin(tag) is not Literal or len(names) != 1 or not isinstance(names[0], str):
        raise TypeError("Administrator requests require one literal operation name")
    payload = hints["return"]
    if interaction == Interaction.CONFIRM:
        variants = get_args(payload)
        if get_origin(payload) is not UnionType or len(variants) != 2 or InputRequiredResult not in variants:
            raise TypeError("Confirmed changes must support an elicitation continuation")
        payload = next(item for item in variants if item is not InputRequiredResult)
    elif InputRequiredResult in get_args(payload) or payload is InputRequiredResult:
        raise TypeError("Only confirmed changes may request elicitation")
    return Operation(tool, names[0], request, OperationResult[tag, payload], handler, guidance, interaction, recovery)


def discover[Request: Model, Payload](handler: Handler[Request, Payload], guidance: str) -> Operation:
    return _operation("admin_discover", handler, guidance, Interaction.READ, "")


def inspect[Request: Model, Payload](handler: Handler[Request, Payload], guidance: str) -> Operation:
    return _operation("admin_inspect", handler, guidance, Interaction.READ, "")


def change[Request: Model, Payload](
    handler: Handler[Request, Payload], guidance: str, *, interaction: Interaction, recovery: str,
) -> Operation:
    if interaction not in (Interaction.REVERSIBLE, Interaction.CONFIRM) or not recovery.strip():
        raise ValueError("Administrator changes require a write policy and recovery guidance")
    return _operation("admin_apply", handler, guidance, interaction, recovery)


class OperationRegistry:
    def __init__(self, tool: ToolName, operations: Iterable[Operation]) -> None:
        entries: dict[str, Operation] = {}
        for entry in operations:
            if entry.tool != tool:
                continue
            if is_setup_operation(tool, {"request": {"operation": entry.name}}):
                raise ValueError(f"Reserved setup operation: {entry.name}")
            if entry.name in entries:
                raise ValueError(f"Duplicate {tool} operation: {entry.name}")
            entries[entry.name] = entry
        if not entries:
            raise ValueError(f"No operations registered for {tool}")
        self.tool = tool
        self.entries = MappingProxyType(entries)
        self._by_request = MappingProxyType({entry.request: entry for entry in entries.values()})
        self.request_type = Annotated[reduce(or_, (op.request for op in entries.values())), Field(discriminator="operation")]
        self.response_type = reduce(or_, (op.response for op in entries.values()))
        self.direct_only = tuple(op for op in entries.values() if op.interaction == Interaction.CONFIRM)

    def description(self) -> str:
        return " ".join(op.description for op in self.entries.values())

    async def dispatch(
        self, services: AdministratorServices, principal: AdministratorPrincipal, request: Model,
    ) -> OperationResult | InputRequiredResult:
        entry = self._by_request[type(request)]
        return await entry.execute(services, principal, request)
