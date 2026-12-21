from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import ConfigDict, Field, model_validator
from starlette.requests import ClientDisconnect

from umbod.config import AppConfig
from umbod.core.administrator.connector_deletion import DeletionRejected
from umbod.core.administrator.deletion_reviews import (
    DeletionReviews, Review, ReviewActor, ReviewDecision, create_deletion_reviews,
)
from umbod.core.callers import CallerContext, DeclaredIssuer, SubjectIdentity
from umbod.core.connectors.downstream_mcp.adapters.identity import machine_identity
from umbod.core.connectors.portable.managed.ports import ManagedConnectorDeletionUnconfirmed
from umbod.core.identity.portable import managed_id_from_permission_id
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.hosting.deletion_review import browser_html
from umbod.rest.authentication.authorization import JwtClaims
from umbod.rest.authentication.deps import get_caller_context, get_verified_access_claims, is_workspace_origin
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.proxies import Model
from umbod.rest.system_settings.dependencies import require_settings_administrator

from .portable.request_body import json_object
from .portable.setup_dependencies import is_workspace_caller, parse_setup_id, require_empty_body
from .portable.setup_errors import invalid_setup_request, setup_not_found, setup_unavailable, setup_write_unconfirmed


DELETION_REVIEWS_PREFIX = "/connector-deletion-reviews"
_STORAGE_ERRORS = (OSError, PersistenceStartupError, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError)
Config = Annotated[AppConfig, Depends(get_app_config)]


class PrepareReview(Model):
    model_config = ConfigDict(extra="forbid", strict=True)
    connector_kind: Literal["downstream_mcp", "portable"]
    connector_id: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.connector_kind == "portable":
            managed_id_from_permission_id(self.connector_id)
        elif (
            self.connector_id.lower().startswith("portable:")
            or self.connector_id != self.connector_id.strip()
            or not self.connector_id.isprintable()
        ):
            raise ValueError("Invalid downstream connector identity")
        return self


class Decision(Model):
    model_config = ConfigDict(extra="forbid", strict=True)
    decision: Literal["approve", "cancel"]


def review_actor(
    request: Request, config: Config,
    caller: Annotated[CallerContext, Depends(get_caller_context)],
    claims: Annotated[JwtClaims, Depends(get_verified_access_claims)],
) -> ReviewActor:
    if not is_workspace_caller(request, caller, config) or machine_identity(claims.claims):
        raise setup_not_found()
    subject = caller.subject
    if not isinstance(subject, SubjectIdentity) or not isinstance(subject.issuer, DeclaredIssuer):
        raise setup_not_found()
    if not subject.subject.strip() or not subject.issuer.value.strip():
        raise setup_not_found()
    return ReviewActor(subject=subject.subject, issuer=subject.issuer.value)


def review_id(interaction_id: str) -> UUID:
    identifier = parse_setup_id(interaction_id)
    if identifier.version != 4:
        raise setup_not_found()
    return identifier


async def get_reviews(
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> DeletionReviews:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except _STORAGE_ERRORS:
        raise setup_unavailable() from None
    return create_deletion_reviews(runtime.database)


def require_workspace_origin(request: Request, config: Config) -> None:
    if not is_workspace_origin(request, config):
        raise setup_not_found()


def require_shell_navigation(request: Request, config: Config) -> None:
    if "origin" not in request.headers and request.headers.getlist("sec-fetch-mode") == ["navigate"]:
        return
    require_workspace_origin(request, config)


router = APIRouter(
    prefix=DELETION_REVIEWS_PREFIX, tags=["connector deletion reviews"],
    dependencies=[Depends(require_settings_administrator), Depends(review_actor)],
)
Identifier = Annotated[UUID, Depends(review_id)]
Reviews = Annotated[DeletionReviews, Depends(get_reviews)]


async def gui_review(identifier: Identifier, reviews: Reviews) -> Review:
    try:
        review = await reviews.inspect(identifier)
    except _STORAGE_ERRORS:
        raise setup_unavailable() from None
    if review is None or review.mechanism == "form_confirmation":
        raise setup_not_found()
    return review


@router.get(
    "/{interaction_id}/review", response_class=HTMLResponse,
    dependencies=[Depends(require_shell_navigation), Depends(require_empty_body)],
)
async def browser_review(
    review: Annotated[Review, Depends(gui_review)], html: Annotated[str | None, Depends(browser_html)],
) -> HTMLResponse:
    if review.mechanism != "browser_review" or html is None:
        raise setup_not_found()
    return HTMLResponse(html)


@router.get("/{interaction_id}", dependencies=[Depends(require_workspace_origin), Depends(require_empty_body)])
async def read_review(identifier: Identifier, reviews: Reviews) -> Review:
    return await gui_review(identifier, reviews)


async def read_review_body[T: Model](request: Request, model: type[T], limit: int) -> T:
    if request.headers.getlist("x-umbod-web-request") != ["1"]:
        raise setup_not_found()
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].partition(";")[0].strip().lower() != "application/json":
        raise invalid_setup_request()
    try:
        payload = await json_object(request, limit, too_large_code="invalid_connector_setup_request")
        return model.model_validate(payload)
    except (ValueError, RecursionError, ClientDisconnect):
        raise invalid_setup_request() from None


async def read_preparation(request: Request) -> PrepareReview:
    return await read_review_body(request, PrepareReview, 4096)


async def read_decision(request: Request) -> ReviewDecision:
    return ReviewDecision((await read_review_body(request, Decision, 256)).decision)


def review_request_schema(model: type[Model]) -> dict[str, object]:
    return {"requestBody": {"required": True, "content": {
        "application/json": {"schema": model.model_json_schema()},
    }}}


@router.post("", dependencies=[Depends(require_workspace_origin)], openapi_extra=review_request_schema(PrepareReview))
async def prepare_review(
    actor: Annotated[ReviewActor, Depends(review_actor)],
    target: Annotated[PrepareReview, Depends(read_preparation)], reviews: Reviews,
) -> Review:
    try:
        result = await reviews.prepare_workspace(target.connector_kind, target.connector_id, actor)
    except _STORAGE_ERRORS:
        raise setup_unavailable() from None
    if result is DeletionRejected.MISSING:
        raise setup_not_found()
    if isinstance(result, DeletionRejected):
        raise HTTPException(409, detail={"code": result.value})
    return result


@router.post(
    "/{interaction_id}/decision", dependencies=[Depends(require_workspace_origin)],
    openapi_extra=review_request_schema(Decision),
)
async def decide_review(
    identifier: Identifier, actor: Annotated[ReviewActor, Depends(review_actor)],
    decision: Annotated[ReviewDecision, Depends(read_decision)], reviews: Reviews,
) -> Review:
    try:
        review = await reviews.decide_gui(identifier, actor, decision)
    except (*_STORAGE_ERRORS, ManagedConnectorDeletionUnconfirmed):
        raise setup_write_unconfirmed() from None
    if review is None:
        return await gui_review(identifier, reviews)
    if review.mechanism == "form_confirmation":
        raise setup_not_found()
    return review
