import ast
from collections.abc import Iterator
from inspect import Parameter, Signature
from math import isfinite
from typing import Any, NamedTuple

from jsonschema import Draft202012Validator


HOST_PARAMETERS = frozenset({"configuration", "context"})
NAMED_KINDS = (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY)
_TYPES = {"str": "string", "bool": "boolean", "int": "integer", "float": "number"}


class HandlerPlan(NamedTuple):
    handler_id: str
    public: tuple[str, ...]
    omitted_nulls: tuple[str, ...]
    configuration: bool
    context: bool
    upload: str


def _parameter(arg: ast.arg, kind: int, default: object) -> Parameter:
    return Parameter(
        arg.arg, kind,
        default=default,
        annotation=Parameter.empty if arg.annotation is None else ast.unparse(arg.annotation),
    )


def _parameters(args: ast.arguments) -> Iterator[Parameter]:
    positional = args.posonlyargs + args.args
    defaults: list[object] = [Parameter.empty] * (len(positional) - len(args.defaults))
    defaults.extend(scalar_literal(node) for node in args.defaults)
    for index, (arg, default) in enumerate(zip(positional, defaults, strict=True)):
        kind = Parameter.POSITIONAL_ONLY if index < len(args.posonlyargs) else Parameter.POSITIONAL_OR_KEYWORD
        yield _parameter(arg, kind, default)
    if args.vararg:
        yield _parameter(args.vararg, Parameter.VAR_POSITIONAL, Parameter.empty)
    for arg, node in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        default = Parameter.empty if node is None else scalar_literal(node)
        yield _parameter(arg, Parameter.KEYWORD_ONLY, default)
    if args.kwarg:
        yield _parameter(args.kwarg, Parameter.VAR_KEYWORD, Parameter.empty)


def handler_signature(args: ast.arguments) -> Signature:
    return Signature(_parameters(args))


def scalar_literal(node: ast.expr) -> object:
    match node:
        case ast.Constant(value=value):
            return _scalar(value)
        case ast.UnaryOp(op=ast.USub() | ast.UAdd(), operand=ast.Constant(value=value)) if type(value) in (int, float):
            return _scalar(-value if isinstance(node.op, ast.USub) else value)
        case _:
            raise ValueError("Expected a literal SDK default")


def _scalar(value: object) -> object:
    if value is None or type(value) in (str, bool, int) or (type(value) is float and isfinite(value)):
        return value
    raise ValueError("Expected a finite scalar default")


def _description(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a nonblank parameter description")
    return value


def _nullable(field: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(field["type"], str):
        raise ValueError("Repeated nullable annotation")
    field["type"] = [field["type"], "null"]
    if "enum" in field:
        field["enum"].append(None)
    return field


def _literal_schema(node: ast.expr) -> dict[str, Any]:
    items = node.elts if isinstance(node, ast.Tuple) else [node]
    if not 1 <= len(items) <= 32:
        raise ValueError("Expected one to 32 literal choices")
    values = [scalar_literal(item) for item in items]
    kind = type(values[0])
    if kind is type(None) or any(type(value) is not kind for value in values):
        raise ValueError("Expected homogeneous scalar choices")
    return {"type": _TYPES[kind.__name__], "enum": values}


def _annotation(node: ast.expr, depth: int) -> dict[str, Any]:
    if depth > 16:
        raise ValueError("Nested annotation exceeds SDK limits")
    match node:
        case ast.Name(id=name) if name in _TYPES:
            return {"type": _TYPES[name]}
        case ast.BinOp(left=inner, op=ast.BitOr(), right=ast.Constant(value=None)):
            return _nullable(_annotation(inner, depth + 1))
        case ast.Subscript(value=ast.Name(id="list"), slice=item):
            return {"type": "array", "items": _annotation(item, depth + 1)}
        case ast.Subscript(value=ast.Name(id=kind) | ast.Attribute(value=ast.Name(id="typing"), attr=kind), slice=item):
            if kind == "Optional":
                return _nullable(_annotation(item, depth + 1))
            if kind == "Literal":
                return _literal_schema(item)
            if kind == "Annotated" and isinstance(item, ast.Tuple) and len(item.elts) == 2:
                inner, description = item.elts
                field = _annotation(inner, depth + 1)
                if "description" in field:
                    raise ValueError("Repeated parameter description")
                return {**field, "description": _description(scalar_literal(description))}
    raise ValueError("Unsupported SDK annotation")


def _parameter_schema(parameter: Parameter, descriptions: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(parameter.annotation, str):
        raise ValueError(f"Missing annotation for '{parameter.name}'")
    try:
        node = ast.parse(parameter.annotation, mode="eval").body
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            node = ast.parse(node.value, mode="eval").body
        field = _annotation(node, 0)
    except (SyntaxError, RecursionError, UnicodeError) as error:
        raise ValueError("Invalid SDK annotation") from error
    field["description"] = _description(descriptions.get(parameter.name, field.get("description")))
    if parameter.default is not Parameter.empty:
        value = _scalar(parameter.default)
        if not Draft202012Validator(field).is_valid(value):
            raise ValueError(f"Invalid default for '{parameter.name}'")
        field["default"] = value
    return field


def resolve_tool(function_name: str, signature: Signature, options: dict[str, Any]) -> dict[str, Any]:
    name = options.get("name", function_name)
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Expected a nonblank SDK tool name")
    resolved = {**options, "name": name}
    if "upload" in options:
        if "input_schema" in options or "parameters" in options:
            raise ValueError("upload tools cannot declare input_schema or parameters")
        if not isinstance(options["upload"], str) or not options["upload"].strip():
            raise ValueError("upload requires a parameter name")
        return resolved
    if "input_schema" in options:
        if "parameters" in options:
            raise ValueError(f"SDK tool '{name}' declares parameter metadata in input_schema")
        return resolved
    descriptions = resolved.pop("parameters", {})
    if not isinstance(descriptions, dict):
        raise ValueError("Expected parameter descriptions")
    fields: dict[str, Any] = {}
    required: list[str] = []
    for parameter in signature.parameters.values():
        if parameter.kind not in NAMED_KINDS:
            raise ValueError("Inference requires named parameters")
        if parameter.name not in HOST_PARAMETERS:
            fields[parameter.name] = _parameter_schema(parameter, descriptions)
            if parameter.default is Parameter.empty:
                required.append(parameter.name)
    if descriptions.keys() - fields.keys():
        raise ValueError("Unknown parameter description")
    resolved["input_schema"] = {
        "type": "object", "properties": fields, "required": required, "additionalProperties": False,
    }
    return resolved
