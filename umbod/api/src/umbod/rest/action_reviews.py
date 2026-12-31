from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import ConfigDict, Field, PositiveInt, RootModel
from starlette.requests import ClientDisconnect

from umbod.config import AppConfig
from umbod.config.identity_policy import filesystem_managed_issuer
from umbod.core.administrator.action_reviews import (
    ActionReview, BindingBatchReview, BindingReview, ActionReviews, GroupReview, MappingResetReview, NamespaceReview,
    Review, ReviewActor, ReviewDecision, SkillSourceReview, create_action_reviews,
)
from umbod.core.connectors.configuration_submission import ConfigurationInvalid, ConfigurationUnavailable
from umbod.core.connectors.sdk.managed.administration import SdkRuntimeConflict, SdkRuntimeUnavailable
from umbod.core.connectors.sdk.managed.binding_batch import BindingBatchMismatch, BindingBatchUnavailable
from umbod.core.connectors.sdk.managed.catalog_models import StaleConfiguration
from umbod.core.connectors.sdk.managed.configuration import ConfigurationAccessDenied, RejectedSettings
from umbod.core.connectors.sdk.managed.http_authentication import SdkHttpAuthenticationError
from umbod.core.connectors.sdk.managed.pinned_source import PinnedSdkSourceUnavailable
from umbod.core.connectors.sdk.managed.ports import (
    ManagedCatalogUnavailable, ManagedConnectorDeletionUnconfirmed, ManagedConnectorNotFound,
)
from umbod.core.filesystem.namespaces import NamespaceDeletionRejection
from umbod.core.groups import (
    GroupDeletionCheckUnavailable, GroupIdentifier, GroupInUse, GroupMapped, GroupNotFound, GroupRevision,
    GroupRevisionConflict,
)
from umbod.core.persistence import PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError
from umbod.core.persistence.runtime import PersistenceStartupError
from umbod.core.skills.configuration import ConfigurationVersion
from umbod.core.skills.deletion import SourceDeletionFailure
from umbod.core.system_settings.provider_group_mappings import (
    EffectiveProviderGroupMappings, ProviderGroupMappingsRevisionConflict,
)
from umbod.rest.mcp_permissions.dependencies import TargetRegistryDependency
from umbod.review_descriptors import ACTION_REVIEW, DELETION, ReviewDescriptor
from umbod.rest.connectors.sdk.binding_reviews import (
    MAX_BATCH_BYTES, ApproveBindings, BindingDecision, BindingService, CancelBindings, CheckSettings, PrepareBindings, binding_error,
)
from umbod.rest.connectors.sdk.configuration import rejection
from umbod.rest.connectors.sdk.request_body import json_object
from umbod.rest.connectors.sdk.setup_dependencies import ManagedAuthority, parse_setup_id, require_empty_body, require_managed_human
from umbod.rest.connectors.sdk.setup_errors import setup_not_found, setup_unavailable, setup_write_unconfirmed
from umbod.rest.connectors.review_shell import (
    Reviewer, browser_shell, require_shell_navigation, require_workspace_origin, workspace_reviewer,
)
from umbod.rest.dependencies import get_connector_api_dependency_factories
from umbod.rest.factories import ConnectorApiDependencyFactories
from umbod.rest.instance_configuration.dependencies import get_app_config
from umbod.rest.proxies import Model
from umbod.rest.system_settings.dependencies import require_settings_administrator


STORAGE_ERRORS = (OSError, PersistenceStartupError, PersistenceBusyError, PersistenceDecodingError, PersistenceOperationError)
BINDING_ERRORS = (
    BindingBatchUnavailable, ManagedCatalogUnavailable, PinnedSdkSourceUnavailable,
    ConfigurationUnavailable, SdkRuntimeUnavailable,
)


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


class PrepareSkillSourceReview(Model):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation: Literal["delete_skill_source"]
    source_id: UUID = Field(strict=False)
    expected_configuration_version: ConfigurationVersion


class PrepareMappingResetReview(Model):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation: Literal["reset_provider_group_mappings"]
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")


Preparation = PrepareGroupReview | PrepareNamespaceReview | PrepareSkillSourceReview | PrepareMappingResetReview
WorkspaceReview = GroupReview | NamespaceReview | SkillSourceReview | MappingResetReview


class PrepareActionReview(RootModel[Preparation]):
    root: Preparation = Field(discriminator="operation")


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
    registry: TargetRegistryDependency,
    request: Request,
    config: Annotated[AppConfig, Depends(get_app_config)],
    factories: Annotated[ConnectorApiDependencyFactories, Depends(get_connector_api_dependency_factories)],
) -> ActionReviews:
    runtime = factories.persistence_runtime
    try:
        await runtime.readiness.ensure_ready()
    except STORAGE_ERRORS:
        raise unavailable(request) from None
    return create_action_reviews(
        runtime.database, namespace_issuer=filesystem_managed_issuer(config), registry=registry,
    )


Actor = Annotated[ReviewActor, Depends(review_actor)]
Identifier = Annotated[UUID, Depends(review_id)]
Reviews = Annotated[ActionReviews, Depends(get_reviews)]


def unavailable(request: Request) -> HTTPException:
    if request.url.path.startswith(ACTION_REVIEW.prefix):
        if request.url.path.endswith("/sdk-bindings"):
            return HTTPException(503, detail={"code": "sdk_bindings_unavailable"})
        operation = getattr(request.state, "review_operation", None)
        if operation == "reset_provider_group_mappings":
            return HTTPException(503, detail={"code": "system_settings_unavailable"})
        if operation == "delete_skill_source":
            return HTTPException(503, detail={"code": "skill_source_deletion_unavailable"})
        if operation == "delete_namespace":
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


def write_unconfirmed() -> HTTPException:
    return HTTPException(503, detail={"code": "action_review_write_unconfirmed", "next_action": "inspect_before_retry"})


def review_router(descriptor: ReviewDescriptor) -> APIRouter:
    connector = descriptor == DELETION
    model = Review if connector else WorkspaceReview | BindingReview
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
        except (ManagedCatalogUnavailable, PinnedSdkSourceUnavailable):
            raise HTTPException(503, detail={"code": "sdk_bindings_unavailable"}) from None
        except (*STORAGE_ERRORS, ManagedConnectorDeletionUnconfirmed):
            if connector:
                raise setup_write_unconfirmed() from None
            raise write_unconfirmed() from None
        if result is None or result.operation != review.operation or result.mechanism == "form_confirmation":
            raise setup_not_found()
        return result

    return routes


router = review_router(ACTION_REVIEW)


@contextmanager
def _binding_failures(request: Request) -> Iterator[None]:
    try:
        yield
    except ConfigurationAccessDenied:
        raise setup_not_found() from None
    except StaleConfiguration:
        raise HTTPException(409, detail={"code": "sdk_binding_changed"}) from None
    except RejectedSettings as error:
        raise rejection(error.rejection) from None
    except ConfigurationInvalid:
        raise HTTPException(422, detail={"code": "configuration_invalid"}) from None
    except SdkHttpAuthenticationError as error:
        raise binding_error(error) from None
    except SdkRuntimeConflict as error:
        raise HTTPException(409, detail={"code": "sdk_runtime_not_eligible", "reason": error.reason}) from None
    except BINDING_ERRORS:
        raise unavailable(request) from None


@router.post(
    "/sdk-bindings", dependencies=[Depends(require_workspace_origin), Depends(require_managed_human)],
    openapi_extra=review_request_schema(PrepareBindings),
)
async def prepare_bindings(
    request: Request, actor: Actor, reviews: Reviews, service: BindingService,
) -> BindingBatchReview:
    body = await read_review_body(request, PrepareBindings, MAX_BATCH_BYTES)
    try:
        with _binding_failures(request):
            return await reviews.prepare_binding_batch(body.command(), actor, service)
    except ManagedConnectorNotFound:
        request.state.review_target_not_found = True
        raise HTTPException(404, detail={"code": "sdk_connector_not_found"}) from None
    except STORAGE_ERRORS:
        raise unavailable(request) from None


@router.get(
    "/{interaction_id}/sdk-bindings", dependencies=[Depends(require_workspace_origin), Depends(require_managed_human), Depends(require_empty_body)],
)
async def inspect_bindings(
    request: Request, actor: Actor, identifier: Identifier, reviews: Reviews,
) -> BindingBatchReview:
    try:
        result = await reviews.inspect_binding_batch(identifier, actor)
    except STORAGE_ERRORS:
        raise unavailable(request) from None
    if result is None:
        raise setup_not_found()
    return result


@router.post(
    "/{interaction_id}/sdk-bindings", dependencies=[Depends(require_workspace_origin)],
    openapi_extra=review_request_schema(ApproveBindings, CancelBindings),
)
async def decide_bindings(
    request: Request, actor: Actor, identifier: Identifier, reviews: Reviews, service: BindingService, check: CheckSettings,
    authority: ManagedAuthority,
) -> BindingBatchReview:
    authority.require_current()
    body = (await read_review_body(request, BindingDecision, MAX_BATCH_BYTES)).root
    try:
        if isinstance(body, CancelBindings):
            result = await reviews.cancel_binding_batch(identifier, actor)
        else:
            with _binding_failures(request):
                result = await reviews.approve_binding_batch(identifier, actor, body.command(), service, check, guard=authority.guard)
    except BindingBatchMismatch:
        raise HTTPException(409, detail={"code": "sdk_review_mismatch"}) from None
    except ManagedConnectorNotFound:
        raise HTTPException(409, detail={"code": "sdk_binding_changed"}) from None
    except STORAGE_ERRORS:
        raise write_unconfirmed() from None
    if result is None:
        raise setup_not_found()
    return result


async def read_preparation(request: Request) -> Preparation:
    target = (await read_review_body(request, PrepareActionReview, 4096)).root
    request.state.review_operation = target.operation
    return target


async def prepare_namespace(
    request: Request, actor: ReviewActor, target: PrepareNamespaceReview, reviews: ActionReviews,
) -> NamespaceReview:
    result = await reviews.prepare_workspace_namespace(
        target.namespace_id, target.expected_revision, target.expected_root_revision, actor,
    )
    if isinstance(result, NamespaceDeletionRejection):
        if result.code == "namespace_not_found":
            request.state.review_target_not_found = True
            raise HTTPException(404, detail={"code": result.code})
        raise HTTPException(503 if result.code == "namespace_unavailable" else 409, detail={"code": result.code})
    return result


@router.post(
    "", dependencies=[Depends(require_workspace_origin)],
    openapi_extra=review_request_schema(
        PrepareGroupReview, PrepareNamespaceReview, PrepareSkillSourceReview, PrepareMappingResetReview,
    ),
)
async def prepare_review(
    request: Request, actor: Actor, target: Annotated[Preparation, Depends(read_preparation)], reviews: Reviews,
) -> WorkspaceReview | EffectiveProviderGroupMappings:
    try:
        if isinstance(target, PrepareNamespaceReview):
            return await prepare_namespace(request, actor, target, reviews)
        if isinstance(target, PrepareMappingResetReview):
            result = await reviews.prepare_workspace_mapping_reset(target.expected_revision, actor)
        elif isinstance(target, PrepareSkillSourceReview):
            result = await reviews.prepare_workspace_skill_source(target.source_id, target.expected_configuration_version, actor)
        else:
            result = await reviews.prepare_workspace_group(target.group_id, target.expected_revision, actor)
    except STORAGE_ERRORS:
        raise unavailable(request) from None
    match result:
        case SourceDeletionFailure.MISSING:
            request.state.review_target_not_found = True
            raise HTTPException(404, detail={"code": result.value})
        case SourceDeletionFailure.CHANGED:
            raise HTTPException(409, detail={"code": result.value})
        case GroupNotFound():
            request.state.review_target_not_found = True
            raise HTTPException(404, detail={"code": "group_not_found"})
        case GroupRevisionConflict() | GroupMapped() | GroupInUse():
            raise HTTPException(409, detail={"code": result.code})
        case ProviderGroupMappingsRevisionConflict():
            raise HTTPException(409, detail={"code": "provider_group_mappings_revision_conflict"})
        case GroupDeletionCheckUnavailable():
            raise unavailable(request)
        case GroupReview() | SkillSourceReview() | MappingResetReview() | EffectiveProviderGroupMappings():
            return result
