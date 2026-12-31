from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response

from umbod.core.administrator.connector_configuration import AdministratorPrincipal
from umbod.core.administrator.grants.patches import ConnectorGrantBatch, NamespaceGrantPatch, SkillGrantPatch
from umbod.core.administrator.grants.policy_changes import GroupGrantOperations
from umbod.core.administrator.grants.target_groups import GroupTargetService
from umbod.core.callers import CallerContext
from umbod.core.filesystem.target_grants import FilesystemGrantManagementService
from umbod.core.group_grants.contracts import GrantTargetNotFound, TargetPolicy
from umbod.core.group_grants.models import GrantName, GrantTarget
from umbod.core.identity import UuidHex
from umbod.core.permissions.management import ConnectorGrantManagementService
from umbod.core.permissions.target_exposure import ExposureOverride, TargetExposureManagementService
from umbod.core.skills.grants import SkillRef
from umbod.core.skills.target_grants import SkillGrantManagementService
from umbod.core.system_settings.group_exposure import GroupExposureService, GroupProviderChange
from umbod.rest.authentication.deps import get_caller_context
from umbod.rest.authentication.managed_administration import (
    ManagedAdministratorDependency,
    require_managed_editor,
)
from umbod.rest.system_settings.dependencies import require_settings_administrator, settings_access_enabled

from .dependencies import (
    AdministratorTargets,
    Config,
    get_connector_grant_management,
    get_filesystem_grant_management,
    get_group_exposure,
    get_group_grant_operations,
    get_group_targets,
    get_skill_grant_management,
    get_target_exposure_management,
)
from .target_grant_models import (
    ConnectorGrantView,
    FilesystemGrantView,
    GroupConnectorView,
    GroupExposureView,
    GroupFilesystemView,
    GroupSkillView,
    PermissionDomainView,
    PermissionTargetCatalogue,
    PermissionTargetPolicyView,
    ReplaceConnectorGrantsRequest,
    ReplaceFilesystemGrantsRequest,
    ReplaceSkillGrantsRequest,
    ReplaceTargetExposureRequest,
    SkillGrantView,
    TargetExposureView,
)
from .target_grant_policy import GrantFailureResponse, TargetGrantRoute, patch_failure, patch_response


router = APIRouter(
    prefix="/targets", route_class=TargetGrantRoute,
    responses={status: {"model": GrantFailureResponse} for status in (401, 403, 404, 409, 422, 500, 503)},
)
Caller = Annotated[CallerContext, Depends(get_caller_context)]
GroupTargets = Annotated[GroupTargetService, Depends(get_group_targets)]
GroupOperations = Annotated[GroupGrantOperations, Depends(get_group_grant_operations)]
GroupExposure = Annotated[GroupExposureService, Depends(get_group_exposure)]
ManagedEditor = Annotated[AdministratorPrincipal, Depends(require_managed_editor)]
ConnectorService = Annotated[
    ConnectorGrantManagementService, Depends(get_connector_grant_management)
]
FilesystemService = Annotated[
    FilesystemGrantManagementService, Depends(get_filesystem_grant_management)
]
SkillService = Annotated[
    SkillGrantManagementService, Depends(get_skill_grant_management)
]
ExposureService = Annotated[
    TargetExposureManagementService, Depends(get_target_exposure_management)
]


@router.get("")
async def list_permission_targets(
    registry: AdministratorTargets,
) -> PermissionTargetCatalogue:
    return PermissionTargetCatalogue(targets=tuple(
        PermissionTargetPolicyView(
            kind=registration.kind,
            administration=registration.policy.administration,
            domains=tuple(
                PermissionDomainView(
                    domain=domain, requires_opt_in=domain in registration.policy.opt_in,
                )
                for domain in sorted(registration.policy.domains)
            ),
        )
        for registration in sorted(registry.adapters, key=lambda entry: entry.kind)
    ))


@dataclass(frozen=True, slots=True)
class Recipient:
    target: GrantTarget
    domain: GrantName
    policy: TargetPolicy


def _recipient_for(domain: GrantName) -> Callable[..., Recipient]:
    def recipient(
        kind: GrantName, target_id: Annotated[UuidHex, Path(alias="id")],
        registry: AdministratorTargets, request: Request,
    ) -> Recipient:
        target = registry.target(kind, target_id)
        policy = registry.require(target, domain)
        if request.method == "PUT" and policy.administration != "replacement":
            raise GrantTargetNotFound
        if request.method == "PATCH" and policy.administration != "group_instance":
            raise GrantTargetNotFound
        return Recipient(target, domain, policy)

    return recipient


ConnectorTarget = Annotated[Recipient, Depends(_recipient_for("connectors"))]
FilesystemTarget = Annotated[Recipient, Depends(_recipient_for("filesystem"))]
SkillTarget = Annotated[Recipient, Depends(_recipient_for("skills"))]
ExposureTarget = Annotated[Recipient, Depends(_recipient_for("tool_exposure"))]


def require_verified_editor(access: ManagedAdministratorDependency, caller: Caller) -> AdministratorPrincipal:
    if not caller.is_verified:
        raise HTTPException(401)
    return access.principal


VerifiedEditor = Annotated[AdministratorPrincipal, Depends(require_verified_editor)]


async def _patch_group(
    principal: AdministratorPrincipal,
    recipient: Recipient,
    change: ConnectorGrantBatch | NamespaceGrantPatch | SkillGrantPatch,
    groups: GroupTargetService,
    operations: GroupGrantOperations,
) -> Response:
    try:
        group = await groups.resolve(principal, recipient.target, recipient.domain)
    except GrantTargetNotFound:
        return patch_failure("group_instance_changed")
    return patch_response(await operations.apply(principal, group, change))


@router.get("/{kind}/{id}/connector-grants")
async def read_connector_grants(
    access: ManagedAdministratorDependency, recipient: ConnectorTarget, service: ConnectorService,
    groups: GroupTargets,
) -> ConnectorGrantView | GroupConnectorView:
    target = recipient.target
    if recipient.policy.administration == "group_instance":
        snapshot = await groups.connectors(access.principal, target)
        return GroupConnectorView(
            target=target, group_id=snapshot.group.group_id, connectors=snapshot.connectors, direct=snapshot.direct,
        )
    return ConnectorGrantView.from_snapshot(target, await service.read(access.principal, target))


@router.patch("/{kind}/{id}/connector-grants", status_code=204)
async def patch_group_connector_grants(
    change: ConnectorGrantBatch,
    recipient: ConnectorTarget,
    access: ManagedAdministratorDependency,
    groups: GroupTargets,
    operations: GroupOperations,
) -> Response:
    if change.exposures and "tool_exposure" not in recipient.policy.domains:
        raise GrantTargetNotFound
    return await _patch_group(access.principal, recipient, change, groups, operations)


@router.put("/{kind}/{id}/connector-grants")
async def replace_connector_grants(
    request: ReplaceConnectorGrantsRequest,
    access: ManagedAdministratorDependency,
    recipient: ConnectorTarget,
    service: ConnectorService,
) -> ConnectorGrantView:
    target = recipient.target
    snapshot = await service.replace(
        access.principal,
        target,
        expected_revision=request.expected_revision,
        direct=tuple(item.to_ref() for item in request.direct),
    )
    return ConnectorGrantView.from_snapshot(target, snapshot)


@router.get("/{kind}/{id}/filesystem-grants")
async def read_filesystem_grants(
    access: ManagedAdministratorDependency,
    recipient: FilesystemTarget,
    service: FilesystemService,
    groups: GroupTargets,
    caller: Caller,
) -> FilesystemGrantView | GroupFilesystemView:
    target = recipient.target
    if recipient.policy.administration == "group_instance":
        snapshot = await groups.filesystem(access.principal, target)
        return GroupFilesystemView(
            target=target, group_id=snapshot.group.group_id, can_edit=caller.is_verified,
            namespaces=snapshot.namespaces, nodes=snapshot.nodes,
        )
    snapshot = await service.read(access.principal, target)
    return FilesystemGrantView.from_snapshot(target, snapshot, can_edit=access.can_edit_opt_ins)


@router.patch("/{kind}/{id}/filesystem-grants", status_code=204)
async def patch_group_filesystem_grants(
    change: NamespaceGrantPatch,
    recipient: FilesystemTarget,
    administrator: VerifiedEditor,
    groups: GroupTargets,
    operations: GroupOperations,
) -> Response:
    return await _patch_group(administrator, recipient, change, groups, operations)


@router.put("/{kind}/{id}/filesystem-grants")
async def replace_filesystem_grants(
    request: ReplaceFilesystemGrantsRequest,
    administrator: ManagedEditor,
    recipient: FilesystemTarget,
    service: FilesystemService,
) -> FilesystemGrantView:
    target = recipient.target
    snapshot = await service.replace(
        administrator,
        target,
        expected_etag=request.expected_etag,
        enabled=request.enabled,
        node_shares_enabled=request.node_shares_enabled,
        direct=request.direct,
    )
    return FilesystemGrantView.from_snapshot(target, snapshot, can_edit=True)


@router.get("/{kind}/{id}/skill-grants")
async def read_skill_grants(
    access: ManagedAdministratorDependency,
    recipient: SkillTarget,
    service: SkillService,
    groups: GroupTargets,
    caller: Caller,
) -> SkillGrantView | GroupSkillView:
    target = recipient.target
    if recipient.policy.administration == "group_instance":
        catalogue = await groups.skills(access.principal, target)
        return GroupSkillView(
            target=target, group_id=catalogue.group_id, can_edit=caller.is_verified, items=catalogue.items,
        )
    snapshot = await service.read(access.principal, target)
    return SkillGrantView.from_snapshot(target, snapshot, can_edit=access.can_edit_opt_ins)


@router.patch("/{kind}/{id}/skill-grants", status_code=204)
async def patch_group_skill_grants(
    change: SkillGrantPatch,
    recipient: SkillTarget,
    administrator: VerifiedEditor,
    groups: GroupTargets,
    operations: GroupOperations,
) -> Response:
    return await _patch_group(administrator, recipient, change, groups, operations)


@router.put("/{kind}/{id}/skill-grants")
async def replace_skill_grants(
    request: ReplaceSkillGrantsRequest,
    administrator: ManagedEditor,
    recipient: SkillTarget,
    service: SkillService,
) -> SkillGrantView:
    target = recipient.target
    snapshot = await service.replace(
        administrator,
        target,
        expected_etag=request.expected_etag,
        enabled=request.enabled,
        direct=tuple(SkillRef(source_id=item.source_id, name=item.name) for item in request.direct),
    )
    return SkillGrantView.from_snapshot(target, snapshot, can_edit=True)


@router.get("/{kind}/{id}/tool-exposure")
async def read_tool_exposure(
    access: ManagedAdministratorDependency,
    recipient: ExposureTarget,
    service: ExposureService,
    groups: GroupExposure,
    caller: Caller,
    request: Request,
    config: Config,
) -> TargetExposureView | GroupExposureView:
    target = recipient.target
    if recipient.policy.administration == "group_instance":
        snapshot = await groups.read(
            access.principal, target, include_providers=caller.is_verified and settings_access_enabled(request, config),
        )
        return GroupExposureView(
            target=target, group_id=snapshot.group.group_id,
            providers=snapshot.providers, overrides=snapshot.overrides,
        )
    snapshot = await service.read(access.principal, target)
    return TargetExposureView.from_snapshot(target, snapshot, can_edit=access.can_edit_opt_ins)


@router.patch(
    "/{kind}/{id}/tool-exposure", status_code=204, dependencies=[Depends(require_settings_administrator)],
)
async def patch_group_exposure(
    change: GroupProviderChange, recipient: ExposureTarget, administrator: VerifiedEditor, service: GroupExposure,
) -> Response:
    return patch_response(await service.patch(administrator, recipient.target, change))


@router.put("/{kind}/{id}/tool-exposure")
async def replace_tool_exposure(
    request: ReplaceTargetExposureRequest,
    administrator: ManagedEditor,
    recipient: ExposureTarget,
    service: ExposureService,
) -> TargetExposureView:
    target = recipient.target
    snapshot = await service.replace(
        administrator,
        target,
        expected_etag=request.expected_etag,
        enabled=request.enabled,
        overrides=tuple(
            ExposureOverride(provider_key=item.provider_key, mode=item.mode)
            for item in request.overrides
        ),
    )
    return TargetExposureView.from_snapshot(target, snapshot, can_edit=True)
