import ast
from collections.abc import Iterator
from inspect import Parameter, Signature

from umbod_sdk.connectors.api.manifest import validate_handler_signature

from umbod.core.connectors.portable.draft_validation.models import DraftDiagnostic, SourcePosition, ValidatedManifestSnapshot


type _Function = ast.FunctionDef | ast.AsyncFunctionDef


def _declarations(tree: ast.Module) -> Iterator[tuple[str, _Function]]:
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for decorator in node.decorator_list:
            match decorator:
                case ast.Attribute(value=ast.Name(id="connector"), attr="configuration_check"):
                    yield "configuration_check", node
                case ast.Call(func=ast.Attribute(value=ast.Name(id="connector"), attr="tool")):
                    yield "tool", node


def _parameters(args: ast.arguments) -> Iterator[Parameter]:
    positional = args.posonlyargs + args.args
    required = len(positional) - len(args.defaults)
    for index, arg in enumerate(positional):
        kind = Parameter.POSITIONAL_ONLY if index < len(args.posonlyargs) else Parameter.POSITIONAL_OR_KEYWORD
        yield Parameter(arg.arg, kind, default=Parameter.empty if index < required else None)
    for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        yield Parameter(arg.arg, Parameter.KEYWORD_ONLY, default=Parameter.empty if default is None else None)
    if args.kwarg:
        yield Parameter(args.kwarg.arg, Parameter.VAR_KEYWORD)


def _invalid(positions: tuple[SourcePosition, ...]) -> DraftDiagnostic:
    return DraftDiagnostic(
        "invalid_handler_signature", "manifest", "error", "Invalid portable handler declaration",
        "Use module-level async def handlers decorated only with @connector.configuration_check or @connector.tool(...). "
        "Accept configuration and context as keywords and match tool arguments to the input schema.", positions,
    )


def handler_signature_errors(source: str, manifest: ValidatedManifestSnapshot) -> tuple[DraftDiagnostic, ...]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, UnicodeError, RecursionError, ValueError):
        return (_invalid(()),)
    schemas = {"configuration_check": [{}], "tool": [tool.input_schema for tool in reversed(manifest.tools)]}
    for kind, function in _declarations(tree):
        position = SourcePosition(function.lineno, function.col_offset + 1)
        if not isinstance(function, ast.AsyncFunctionDef) or len(function.decorator_list) != 1 or not schemas[kind]:
            return (_invalid((position,)),)
        try:
            validate_handler_signature(kind, Signature(_parameters(function.args)), schemas[kind].pop())
        except ValueError:
            return (_invalid((position,)),)
    if any(schemas.values()):
        return (_invalid(()),)
    return ()
