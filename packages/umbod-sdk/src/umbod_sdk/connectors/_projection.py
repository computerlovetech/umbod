import ast
from collections.abc import Callable
from inspect import Signature, getsource
from textwrap import dedent
from typing import TYPE_CHECKING, Any, Unpack as Unpack

from umbod_sdk.connectors.types import ConnectorOptions as ConnectorOptions
from umbod_sdk.connectors.uploaded_file import UploadedFile as UploadedFile

if TYPE_CHECKING:
    from umbod_sdk.connectors.declaration import Connector


def _signature(function: Callable[..., Any]) -> Signature:
    from umbod_sdk.connectors.api.handler_contract import handler_signature

    try:
        tree = ast.parse(dedent(getsource(function)))
    except (OSError, SyntaxError, TypeError, RecursionError):
        raise ValueError("Expected SDK handler source") from None
    if len(tree.body) != 1 or not isinstance(node := tree.body[0], ast.FunctionDef | ast.AsyncFunctionDef):
        raise ValueError("Expected an SDK function declaration")
    if node.name != function.__name__:
        raise ValueError("Replaced SDK function")
    return handler_signature(node.args)


def tool_options(function: Callable[..., Any], options: dict[str, Any]) -> dict[str, Any]:
    from umbod_sdk.connectors.api.handler_contract import resolve_tool

    return resolve_tool(function.__name__, _signature(function), options)


def export_manifest(connector: Connector, manifest: dict[str, Any]) -> dict[str, Any]:
    from umbod_sdk.connectors.api.manifest import validate_manifest_schemas
    from umbod_sdk.connectors.declaration import Connector

    checked = validate_manifest_schemas(manifest)
    check_id = checked["configuration_check_handler_id"]
    _validate_handler(check_id, Connector._handler(connector, check_id), {}, upload="")
    for kind in ("tools", "prompts", "resources"):
        for record in checked.get(kind, []):
            handler_id = record["handler_id"]
            _validate_handler(
                handler_id, Connector._handler(connector, handler_id), record["input_schema"], upload=record.get("upload", "")
            )
    return checked


def _validate_handler(
    handler_id: str, handler: Callable[..., Any], schema: dict[str, Any], *, upload: str
) -> None:
    from umbod_sdk.connectors.api.manifest import validate_handler_signature

    validate_handler_signature(handler_id, _signature(handler), schema, upload=upload)
