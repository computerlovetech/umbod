import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastmcp import FastMCP
from fastmcp.tools.base import Tool
from jsonschema import FormatChecker
from jsonschema.protocols import Validator
from jsonschema.validators import validator_for
from mcp.server.request_state import RequestStateSecurity

from umbod.mcp.signals import McpInvocationPublisher
from umbod.mcp.tools import McpObservedToolRegistrar
from umbod.mcp.tools.registration import tool_result_is_error


@dataclass(frozen=True)
class BuiltinTool[State]:
    bind: Callable[[State], Tool]
    operations: frozenset[str]


@dataclass(frozen=True)
class FastMcpTestApplicationFactory[State]:
    tools: tuple[BuiltinTool[State], ...]

    def create(
        self, state: State, publisher: McpInvocationPublisher, security: RequestStateSecurity,
    ) -> FastMCP:
        server = FastMCP(request_state_security=security)
        registrar = McpObservedToolRegistrar(server, publisher)
        for definition in self.tools:
            registrar.register_tool(
                definition.bind(state), result_is_error=tool_result_is_error,
                operation_names=definition.operations, builtin_response=True,
            )
        return server


class CheckedToolSchemas:
    def __init__(self, *, reuse: bool) -> None:
        self._reuse = reuse
        self._checked: set[tuple[type[Validator], str]] = set()

    def check(self, schema: dict[str, Any], validator: type[Validator]) -> None:
        if not self._reuse:
            validator.check_schema(schema)
            return
        key = validator, json.dumps(schema, sort_keys=True, allow_nan=False)
        if key not in self._checked:
            validator.check_schema(schema)
            self._checked.add(key)

    def validate(
        self, instance: object, schema: dict[str, Any], *, format_checker: FormatChecker | None = None,
    ) -> None:
        validator = validator_for(schema)
        self.check(schema, validator)
        validator(schema, format_checker=format_checker).validate(instance)
