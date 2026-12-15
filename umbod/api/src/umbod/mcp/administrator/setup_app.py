from collections.abc import Sequence
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE
from fastmcp.server.dependencies import get_context
from fastmcp.tools import Tool
from fastmcp.utilities.authorization import AuthContext

from umbod.mcp.portable_drafts import PortableDraftAccess


SETUP_APP_URI = "ui://umbod/connector-setup/index.html"
SETUP_APP_BUNDLE = Path(__file__).parents[2] / "hosting/frontend_assets/connector-setup/index.html"
_API = Path(__file__).parents[4]
_LOCAL_BUILD = _API.parent / "frontend/build/connector-setup/index.html"


def _asset() -> Path:
    if SETUP_APP_BUNDLE.is_file() or not (_API / "pyproject.toml").is_file():
        return SETUP_APP_BUNDLE
    return _LOCAL_BUILD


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


def register_setup_app(server: FastMCP, access: PortableDraftAccess) -> None:
    async def authorized(context: AuthContext) -> bool:
        return setup_app_available() and await access.authorize_resource(context)

    @server.resource(
        SETUP_APP_URI, name="connector_setup_app", title="Connector setup",
        description="Review portable settings and explicitly publish the approved revision.",
        mime_type=UI_MIME_TYPE, auth=authorized,
    )
    def connector_setup_app() -> str:
        return _asset().read_text(encoding="utf-8")
