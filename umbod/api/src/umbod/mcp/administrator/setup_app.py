import json
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from fastmcp import FastMCP
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE
from fastmcp.server.dependencies import get_context
from fastmcp.utilities.authorization import AuthContext

from umbod.mcp.portable_drafts import PortableDraftAccess
from umbod.review_descriptors import SUPPORTED_REVIEWS, ReviewDescriptor
from umbod.standalone_assets import standalone_asset


if TYPE_CHECKING:
    from .review_delivery import ReviewDelivery


_ORIGIN_PIN = "__UMBOD_ADMIN_REVIEW_ORIGIN__"
SETUP_APP_URI = "ui://umbod/connector-setup/index.html"
SETUP_APP_BUNDLE = Path(__file__).parents[2] / "hosting/frontend_assets/connector-setup/index.html"


def _asset() -> Path:
    return standalone_asset(SETUP_APP_BUNDLE)


def _supports(html: str, reviews: tuple[ReviewDescriptor, ...]) -> bool:
    return html.count(_ORIGIN_PIN) == 1 and any(review.declared_in(html) for review in reviews)


def review_app_available(*reviews: ReviewDescriptor) -> bool:
    try:
        return _supports(_asset().read_text(encoding="utf-8"), reviews)
    except (OSError, UnicodeDecodeError):
        return False


def setup_app_available() -> bool:
    try:
        return get_context().client_supports_extension(UI_EXTENSION_ID) and _asset().is_file()
    except RuntimeError:
        return False


def register_setup_app(
    server: FastMCP, access: PortableDraftAccess, delivery: "ReviewDelivery", administrator_authorized: Callable[[], bool],
) -> Callable[[], bool]:
    def trusted_host() -> bool:
        return administrator_authorized() and delivery.trusted_app_host(get_context())

    def review_access() -> bool:
        return trusted_host() and review_app_available(*SUPPORTED_REVIEWS)

    async def authorized(context: AuthContext) -> bool:
        return setup_app_available() and (review_access() or await access.authorize_resource(context))

    @server.resource(
        SETUP_APP_URI, name="connector_setup_app", title="Administrator review",
        description=(
            "Review portable settings, personal OAuth, provider group mapping resets or deletion of portable HTTP "
            "bindings, skill sources, shared namespaces, groups or connectors before explicitly approving a change."
        ),
        mime_type=UI_MIME_TYPE, auth=authorized,
    )
    def connector_setup_app() -> str:
        html = _asset().read_text(encoding="utf-8")
        origin = delivery.workspace_origin if trusted_host() and _supports(html, SUPPORTED_REVIEWS) else ""
        pin = json.dumps(origin)[1:-1].replace("<", "\\u003c").replace("'", "\\u0027")
        return html.replace(_ORIGIN_PIN, pin)

    return review_access
