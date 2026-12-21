from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from fastmcp import Context
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE

from umbod.mcp.elicitation.protocol import ConfirmationCall

from .setup_app import deletion_app_available


_REVIEW_EXTENSION = "tech.umbod/admin-review"


def _negotiated(context: Context) -> bool:
    try:
        capabilities = context.session.client_capabilities
    except RuntimeError:
        return False
    if capabilities is None or not capabilities.extensions:
        return False
    ui = capabilities.extensions.get(UI_EXTENSION_ID)
    review = capabilities.extensions.get(_REVIEW_EXTENSION)
    if not isinstance(ui, dict) or not isinstance(review, dict):
        return False
    mime_types = ui.get("mimeTypes")
    return (
        isinstance(mime_types, list) and UI_MIME_TYPE in mime_types
        and type(review.get("version")) is int and review["version"] == 1
        and review.get("isolatedWorkspaceOrigin") is True
        and review.get("authenticatedSameOriginRest") is True
    )


@dataclass(frozen=True, slots=True)
class ReviewDelivery:
    workspace_origin: str
    trusted_app_client_ids: tuple[str, ...]
    host_verified: Callable[[Context, tuple[str, ...]], bool]
    browser_available: Callable[[], bool]
    client_id: Callable[[Context], str]

    def embedded_eligible(self, call: ConfirmationCall) -> bool:
        return self.can_serve_app(call.context)

    def can_serve_app(self, context: Context) -> bool:
        return (
            bool(self.trusted_app_client_ids) and not context.is_background_task
            and _negotiated(context) and self.host_verified(context, self.trusted_app_client_ids)
            and deletion_app_available()
        )

    def browser_eligible(self) -> bool:
        return self.browser_available()

    def review_url(self, interaction_id: UUID) -> str:
        return f"{self.workspace_origin}/api/admin/connector-deletion-reviews/{interaction_id}/review"
