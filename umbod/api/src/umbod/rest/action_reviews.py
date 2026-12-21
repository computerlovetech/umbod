from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import ConfigDict, Field, PositiveInt, RootModel
from starlette.requests import ClientDisconnect

from umbod.config import AppConfig
from umbod.config.identity_policy import filesystem_managed_issuer
from umbod.core.administrator.deletion_reviews import (
    ActionReview, DeletionReviews, GroupReview, NamespaceReview, Review, ReviewActor, ReviewDecision,
    create_deletion_reviews,
)
from umbod.core.connectors.portable.managed.ports import ManagedConnectorDeletionUnconfirmed
from umbod.core.filesystem.namespaces import NamespaceDeletionRejection
from umbod.core.groups import (
    GroupDeletionCheckUnavailable, GroupIdentifier, GroupInUse, GroupMapped, GroupNotFound, GroupRevision,
    GroupRevisionConflict,
)
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.review_descriptors import ACTION_REVIEW, DELETION, ReviewDescriptor
from umbod.rest.connectors.portable.request_body import json_object
from umbod.rest.connectors.portable.setup_dependencies import parse_setup_id, require_empty_body
from umbod.rest.connectors.portable.setup_errors import setup_not_found, setup_unavailable, setup_write_unconfirmed
from umbod.rest.connectors.review_shell import (
    Reviewer, browser_shell, require_shell_navigation, require_workspace_origin, workspace_reviewer,
)
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.proxies import Model
from umbod.rest.system_settings.dependencies import require_settings_administrator


STORAGE_ERRORS = (OSError, PersistenceStartupError, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError)


class PrepareGroupReview(GroupIdentifier):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation: Literal["delete_group"]
    expected_revision: GroupRevision


class PrepareNamespaceReview(Model):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation: Literal["delete_namespace"]
    namespace_id: UUID = Field(strict=False)
    expected_revision: PositiveInt
    expected_root_revision: PositiveInt


class PrepareActionReview(RootModel[PrepareGroupReview | PrepareNamespaceReview]):
    root: PrepareGroupReview | PrepareNamespaceReview = Field(discriminator="operation")


class Decision(Model):
    model_config = ConfigDict(extra="forbid", strict=True)
    decision: Literal["approve", "cancel"]


def review_actor(human: Annotated[Reviewer, Depends(workspace_reviewer)]) -> ReviewActor:
    return ReviewActor(subject=human.subject, issuer=human.issuer)


def review_id(interaction_id: str) -> UUID:
    identifier = parse_setup_id(interaction_id)
    if identifier.version != 4:
        raise setup_not_found()
    return identifier


async def get_reviews(
    request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> DeletionReviews:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except STORAGE_ERRORS:
        raise unavailable(request) from None
    return create_deletion_reviews(runtime.database, namespace_issuer=filesystem_managed_issuer(config))


Actor = Annotated[ReviewActor, Depends(review_actor)]
Identifier = Annotated[UUID, Depends(review_id)]
Reviews = Annotated[DeletionReviews, Depends(get_reviews)]


def unavailable(request: Request) -> HTTPException:
    if request.url.path.startswith(ACTION_REVIEW.prefix):
        if getattr(request.state, "review_operation", None) == "delete_namespace":
            return HTTPException(503, detail={"code": "namespace_unavailable"})
        return HTTPException(503, detail={"code": "group_deletion_check_unavailable"})
    return setup_unavailable()


async def read_review_body[T: Model | RootModel](request: Request, model: type[T], limit: int) -> T:
    if request.headers.getlist("x-umbod-web-request") != ["1"]:
        raise setup_not_found()
    code = (
        "invalid_action_review_request" if request.url.path.startswith(ACTION_REVIEW.prefix)
        else "invalid_connector_setup_request"
    )
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(422, detail={"code": code})
    try:
        payload = await json_object(request, limit, too_large_code=code)
        return model.model_validate(payload)
    except (ValueError, RecursionError, ClientDisconnect):
        raise HTTPException(422, detail={"code": code}) from None


async def read_decision(request: Request) -> ReviewDecision:
    return ReviewDecision((await read_review_body(request, Decision, 256)).decision)


def review_request_schema(*models: type[Model]) -> dict[str, object]:
    schemas = [model.model_json_schema() for model in models]
    return {"requestBody": {"required": True, "content": {
        "application/json": {"schema": schemas[0] if len(schemas) == 1 else {"oneOf": schemas}},
    }}}


def review_router(descriptor: ReviewDescriptor) -> APIRouter:
    connector = descriptor == DELETION
    model = Review if connector else GroupReview | NamespaceReview
    routes = APIRouter(
        prefix=descriptor.prefix.removeprefix("/api/admin"),
        tags=["connector deletion reviews" if connector else "action reviews"],
        dependencies=[Depends(require_settings_administrator), Depends(review_actor)],
    )

    async def inspect_review(request: Request, identifier: Identifier, reviews: Reviews) -> ActionReview:
        try:
            result = await reviews.inspect(identifier)
        except STORAGE_ERRORS:
            raise unavailable(request) from None
        if not isinstance(result, model) or result.mechanism == "form_confirmation":
            raise setup_not_found()
        return result

    @routes.get(
        "/{interaction_id}/review", response_class=HTMLResponse,
        dependencies=[Depends(require_shell_navigation), Depends(require_empty_body)],
    )
    async def browser_review(
        review: Annotated[ActionReview, Depends(inspect_review)],
        shell: Annotated[HTMLResponse, Depends(browser_shell(descriptor))],
    ) -> HTMLResponse:
        if review.mechanism != "browser_review":
            raise setup_not_found()
        return shell

    @routes.get(
        "/{interaction_id}", response_model=model,
        dependencies=[Depends(require_workspace_origin), Depends(require_empty_body)],
    )
    async def read_review(review: Annotated[ActionReview, Depends(inspect_review)]) -> ActionReview:
        return review

    @routes.post(
        "/{interaction_id}/decision", response_model=model, dependencies=[Depends(require_workspace_origin)],
        openapi_extra=review_request_schema(Decision),
    )
    async def decide_review(
        actor: Actor, decision: Annotated[ReviewDecision, Depends(read_decision)], reviews: Reviews,
        review: Annotated[ActionReview, Depends(inspect_review)],
    ) -> ActionReview:
        try:
            result = await reviews.decide_gui(review.interaction_id, actor, decision, operation=review.operation)
        except (*STORAGE_ERRORS, ManagedConnectorDeletionUnconfirmed):
            if connector:
                raise setup_write_unconfirmed() from None
            raise HTTPException(503, detail={
                "code": "action_review_write_unconfirmed", "next_action": "inspect_before_retry",
            }) from None
        if result is None or result.operation != review.operation or result.mechanism == "form_confirmation":
            raise setup_not_found()
        return result

    return routes


router = review_router(ACTION_REVIEW)


async def read_preparation(request: Request) -> PrepareGroupReview | PrepareNamespaceReview:
    target = (await read_review_body(request, PrepareActionReview, 4096)).root
    request.state.review_operation = target.operation
    return target


async def prepare_namespace(
    request: Request, actor: ReviewActor, target: PrepareNamespaceReview, reviews: DeletionReviews,
) -> NamespaceReview:
    try:
        result = await reviews.prepare_workspace_namespace(
            target.namespace_id, target.expected_revision, target.expected_root_revision, actor,
        )
    except STORAGE_ERRORS:
        raise unavailable(request) from None
    if isinstance(result, NamespaceDeletionRejection):
        if result.code == "namespace_not_found":
            request.state.review_target_not_found = True
            raise HTTPException(404, detail={"code": result.code})
        raise HTTPException(503 if result.code == "namespace_unavailable" else 409, detail={"code": result.code})
    return result


@router.post(
    "", dependencies=[Depends(require_workspace_origin)],
    openapi_extra=review_request_schema(PrepareGroupReview, PrepareNamespaceReview),
)
async def prepare_review(
    request: Request, actor: Actor, target: Annotated[PrepareGroupReview | PrepareNamespaceReview, Depends(read_preparation)],
    reviews: Reviews,
) -> GroupReview | NamespaceReview:
    if isinstance(target, PrepareNamespaceReview):
        return await prepare_namespace(request, actor, target, reviews)
    try:
        result = await reviews.prepare_workspace_group(target.group_id, target.expected_revision, actor)
    except STORAGE_ERRORS:
        raise unavailable(request) from None
    match result:
        case GroupNotFound():
            request.state.review_target_not_found = True
            raise HTTPException(404, detail={"code": "group_not_found"})
        case GroupRevisionConflict():
            raise HTTPException(409, detail={"code": "group_revision_conflict"})
        case GroupMapped():
            raise HTTPException(409, detail={"code": "group_mapped"})
        case GroupInUse():
            raise HTTPException(409, detail={"code": "group_in_use"})
        case GroupDeletionCheckUnavailable():
            raise unavailable(request)
        case GroupReview():
            return result
