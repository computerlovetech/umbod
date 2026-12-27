import ast
from collections.abc import Iterator
from dataclasses import dataclass
from inspect import Signature
from typing import Any

from umbod_sdk.connectors.api.handler_contract import HandlerPlan, handler_signature, resolve_tool
from umbod_sdk.connectors.api.manifest import validate_handler_signature

from umbod.core.connectors.sdk.draft_validation.models import DraftDiagnostic, SourcePosition, ValidatedManifestSnapshot


type _Function = ast.FunctionDef | ast.AsyncFunctionDef
_KINDS = ("configuration_check", "tool", "prompt", "resource")


class InvalidRegistry(ValueError):
    pass


class InvalidHandler(ValueError):
    def __init__(self, *positions: SourcePosition) -> None:
        self.diagnostic = DraftDiagnostic(
            "invalid_handler_signature", "manifest", "error", "Invalid SDK handler declaration",
            "Use a unique module-level function with one connector decorator. Match named parameters to the schema "
            "or supply supported annotations, descriptions and literal defaults for inference. "
            "Request configuration or context only by name.", positions,
        )
        super().__init__(self.diagnostic.message)


@dataclass(frozen=True, slots=True)
class Declaration:
    kind: str
    name: str
    position: SourcePosition
    signature: Signature

    def tool(self, options: dict[str, Any]) -> dict[str, Any]:
        try:
            return resolve_tool(self.name, self.signature, options)
        except (ValueError, TypeError, RecursionError, OverflowError):
            raise InvalidHandler(self.position) from None

    def plan(self, handler_id: str, schema: dict[str, Any], upload: str) -> HandlerPlan:
        try:
            return validate_handler_signature(handler_id, self.signature, schema, upload=upload)
        except (ValueError, TypeError, RecursionError, OverflowError):
            raise InvalidHandler(self.position) from None


@dataclass(frozen=True, slots=True)
class Declarations:
    entries: tuple[Declaration, ...]

    def bindings(self) -> dict[str, list[tuple[str, int]]]:
        return {
            kind: [(entry.name, index) for index, entry in enumerate(self.entries) if entry.kind == kind]
            for kind in _KINDS
        }

    def tools(self, raw: object) -> list[dict[str, Any]]:
        tools = [entry for entry in self.entries if entry.kind == "tool"]
        if not isinstance(raw, list) or len(raw) != len(tools) or not all(isinstance(item, dict) for item in raw):
            raise InvalidHandler()
        return [entry.tool(options) for entry, options in zip(tools, raw, strict=True)]

    def plans(self, manifest: ValidatedManifestSnapshot) -> dict[str, HandlerPlan]:
        records = {
            "configuration_check": iter([(manifest.configuration_check_handler_id, {}, "")]),
            "tool": iter((tool.handler_id, tool.input_schema, tool.upload) for tool in manifest.tools),
            "prompt": iter((prompt.handler_id, prompt.input_schema, "") for prompt in manifest.prompts),
            "resource": iter((resource.handler_id, resource.input_schema, "") for resource in manifest.resources),
        }
        plans: dict[str, HandlerPlan] = {}
        for entry in self.entries:
            record = next(records[entry.kind], None)
            if not record or record[0] in plans:
                raise InvalidHandler(entry.position)
            plans[record[0]] = entry.plan(*record)
        if any(next(items, None) for items in records.values()):
            raise InvalidHandler()
        return plans


def _declaration(function: _Function, kind: str) -> Declaration:
    position = SourcePosition(function.lineno, function.col_offset + 1)
    if len(function.decorator_list) != 1:
        raise InvalidHandler(position)
    try:
        return Declaration(kind, function.name, position, handler_signature(function.args))
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise InvalidHandler(position) from None


def _bindings(node: ast.AST) -> tuple[str, ...]:
    match node:
        case ast.Name(id=name, ctx=ast.Store() | ast.Del()):
            return (name,)
        case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name):
            return (name,)
        case ast.alias(name=name, asname=alias):
            return (alias or name.partition(".")[0],)
        case ast.ExceptHandler(name=str(name)) | ast.MatchAs(name=str(name)) | ast.MatchStar(name=str(name)):
            return (name,)
        case ast.MatchMapping(rest=str(name)):
            return (name,)
        case ast.Global(names=names):
            return tuple(names)
    return ()


def _connector_access(tree: ast.Module, decorators: set[ast.Attribute]) -> None:
    access: set[ast.AST] = set()
    for statement in tree.body:
        match statement:
            case ast.Assign(targets=[ast.Name(id="connector") as target], value=ast.Call()):
                access.add(target)
            case ast.AnnAssign(target=ast.Name(id="connector") as target, value=ast.Call()):
                access.add(target)
    if len(access) != 1:
        raise InvalidRegistry()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "connector":
            if node in decorators or node.attr in {
                "id", "name", "description", "capability_description", "configuration", "manifest", "_handler",
                "_target_options", "_connection_options",
            }:
                access.add(node.value)
            elif node.attr in _KINDS:
                raise InvalidHandler(SourcePosition(node.lineno, node.col_offset + 1))
            else:
                raise InvalidRegistry()
    if any(isinstance(node, ast.Name) and node.id == "connector" and node not in access for node in ast.walk(tree)):
        raise InvalidRegistry()


def _verify_bindings(tree: ast.Module, functions: set[_Function], decorators: set[ast.Attribute]) -> None:
    protected = {node.name for node in functions}
    if len(protected) != len(functions) or "connector" in protected:
        raise InvalidHandler()
    _connector_access(tree, decorators)
    pending: list[ast.AST] = [tree]
    while pending:
        node = pending.pop()
        bound = _bindings(node)
        if "*" in bound or any(name.startswith("_umbod_") for name in bound):
            raise InvalidHandler()
        if node not in functions and protected.intersection(bound):
            raise InvalidHandler(SourcePosition(node.lineno, node.col_offset + 1))
        if isinstance(node, ast.Attribute) and node.attr in _KINDS and not isinstance(node.ctx, ast.Load):
            raise InvalidRegistry()
        if "connector" in bound and not isinstance(node, ast.Name):
            raise InvalidRegistry()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            pending.extend(node.decorator_list)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                pending.append(node.args)
        else:
            pending.extend(ast.iter_child_nodes(node))
    for node in ast.walk(tree):
        if isinstance(node, ast.Global) and any(
            name in protected or name == "connector" or name.startswith("_umbod_") for name in node.names
        ):
            raise InvalidHandler()


def _registrations(tree: ast.Module) -> Iterator[tuple[_Function, ast.expr, ast.Attribute]]:
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for decorator in node.decorator_list:
            match decorator:
                case ast.Attribute(value=ast.Name(id="connector"), attr="configuration_check"):
                    yield node, decorator, decorator
                case ast.Call(func=ast.Attribute(value=ast.Name(id="connector"), attr=kind) as attribute) if kind in _KINDS[1:]:
                    yield node, decorator, attribute


@dataclass(frozen=True, slots=True)
class EntrySource:
    code: str
    tree: ast.Module
    original_lines: tuple[int, ...]


def entry_source(source: str) -> EntrySource:
    try:
        tree = ast.parse(source)
    except (SyntaxError, UnicodeError, RecursionError, ValueError):
        tree = ast.Module(body=[], type_ignores=[])
    boundaries = {node.lineno for node, _, _ in _registrations(tree)}
    lines: list[str] = []
    positions: list[int] = []
    for line, text in enumerate(source.split("\n"), 1):
        if line in boundaries:
            lines.append("@_umbod_capture")
            positions.append(line)
        lines.append(text)
        positions.append(line)
    return EntrySource("\n".join(lines), tree, tuple(positions))


def declarations(tree: ast.Module) -> Declarations:
    entries: list[Declaration] = []
    functions: set[_Function] = set()
    decorators: set[ast.Attribute] = set()
    for node, decorator, attribute in _registrations(tree):
        if isinstance(decorator, ast.Call) and any(keyword.arg is None for keyword in decorator.keywords):
            raise InvalidHandler(SourcePosition(node.lineno, node.col_offset + 1))
        entries.append(_declaration(node, attribute.attr))
        functions.add(node)
        decorators.add(attribute)
    if sum(entry.kind == "configuration_check" for entry in entries) != 1:
        raise InvalidHandler()
    _verify_bindings(tree, functions, decorators)
    return Declarations(tuple(entries))
