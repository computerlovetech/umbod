import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from fastmcp import FastMCP
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE
from fastmcp.server.dependencies import get_context
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import Tool
from fastmcp.utilities.authorization import AuthContext
from mcp.types import ListToolsRequest

from umbod.mcp.portable_drafts import PortableDraftAccess
from umbod.standalone_assets import standalone_asset


if TYPE_CHECKING:
    from .review_delivery import ReviewDelivery


_ORIGIN_PIN = "__UMBOD_ADMIN_REVIEW_ORIGIN__"
SETUP_APP_URI = "ui://umbod/connector-setup/index.html"
SETUP_APP_BUNDLE = Path(__file__).parents[2] / "hosting/frontend_assets/connector-setup/index.html"


def _asset() -> Path:
    return standalone_asset(SETUP_APP_BUNDLE)


def deletion_app_available() -> bool:
    try:
        return _asset().read_text(encoding="utf-8").count(_ORIGIN_PIN) == 1
    except (OSError, UnicodeDecodeError):
        return False


def setup_app_available() -> bool:
    try:
        return get_context().client_supports_extension(UI_EXTENSION_ID) and _asset().is_file()
    except RuntimeError:
        return False


def with_setup_app(tools: Sequence[Tool]) -> Sequence[Tool]:
    if not setup_app_available():
        return tools
    return [
        tool.model_copy(update={"meta": {**(tool.meta or {}), "ui": {"resourceUri": SETUP_APP_URI}}})
        if tool.name == "admin_apply" else tool
        for tool in tools
    ]


class _DeletionAppVisibility(Middleware):
    def __init__(self, eligible: Callable[[], bool]) -> None:
        self._eligible = eligible

    async def on_list_tools(
        self, context: MiddlewareContext[ListToolsRequest], call_next: CallNext[ListToolsRequest, Sequence[Tool]],
    ) -> Sequence[Tool]:
        tools = await call_next(context)
        return with_setup_app(tools) if self._eligible() else tools


def register_setup_app(
    server: FastMCP, access: PortableDraftAccess, delivery: "ReviewDelivery", administrator_authorized: Callable[[], bool],
) -> None:
    def deletion_access() -> bool:
        return administrator_authorized() and delivery.can_serve_app(get_context())

    async def authorized(context: AuthContext) -> bool:
        return setup_app_available() and (deletion_access() or await access.authorize_resource(context))

    if delivery.trusted_app_client_ids:
        server.add_middleware(_DeletionAppVisibility(deletion_access))

    @server.resource(
        SETUP_APP_URI, name="connector_setup_app", title="Connector review",
        description="Review connector deletion or portable settings before explicitly approving a change.",
        mime_type=UI_MIME_TYPE, auth=authorized,
    )
    def connector_setup_app() -> str:
        origin = delivery.workspace_origin if deletion_access() else ""
        pin = json.dumps(origin)[1:-1].replace("<", "\\u003c").replace("'", "\\u0027")
        return _asset().read_text(encoding="utf-8").replace(_ORIGIN_PIN, pin)
