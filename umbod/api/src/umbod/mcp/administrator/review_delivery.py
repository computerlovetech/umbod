from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from fastmcp import Context
from fastmcp.apps import UI_EXTENSION_ID, UI_MIME_TYPE

from umbod.core.connectors.portable.drafts import AdministratorDraftAuthor
from umbod.review_descriptors import ReviewDescriptor

from .setup_app import SETUP_APP_URI, review_app_available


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
    require_author: Callable[[], AdministratorDraftAuthor]
    workspace_origin: str
    trusted_app_client_ids: tuple[str, ...]
    host_verified: Callable[[Context, tuple[str, ...]], bool]
    browser_available: Callable[[ReviewDescriptor], bool]
    client_id: Callable[[Context], str]

    def trusted_app_host(self, context: Context) -> bool:
        return (
            bool(self.trusted_app_client_ids) and not context.is_background_task
            and _negotiated(context) and self.host_verified(context, self.trusted_app_client_ids)
        )


@dataclass(frozen=True, slots=True)
class ReviewPresentation:
    delivery: ReviewDelivery
    descriptor: ReviewDescriptor
    context: Context
    form_confirmation: Callable[[], bool]

    def embedded_review(self) -> bool:
        return self.delivery.trusted_app_host(self.context) and review_app_available(self.descriptor)

    def browser_review(self) -> bool:
        return self.delivery.browser_available(self.descriptor)

    def present(self, mechanism: str, reference: UUID) -> str | None:
        if mechanism == "embedded_review" and self.embedded_review():
            return SETUP_APP_URI
        if mechanism == "browser_review" and self.browser_review():
            return f"{self.delivery.workspace_origin}{self.descriptor.prefix}/{reference}/review"
        return None
