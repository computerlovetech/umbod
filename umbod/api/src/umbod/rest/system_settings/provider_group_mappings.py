from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from umbod.core.system_settings.provider_group_mappings import (
    EffectiveProviderGroupMappings,
    InvalidProviderGroupMappingsEdit,
    ProviderGroupMappingsRevisionConflict,
    ProviderGroupMappingsService,
    UnregisteredMappingGroups,
    UpdateProviderGroupMappings,
)

from .dependencies import AuthorizedSettings, get_authorized_provider_group_mappings
from .route_policy import SystemSettingsRoute

router = APIRouter(prefix="/provider-group-mappings", route_class=SystemSettingsRoute)
MappingsAccess = Annotated[
    AuthorizedSettings[ProviderGroupMappingsService],
    Depends(get_authorized_provider_group_mappings),
]


@router.get("")
async def get_provider_group_mappings(
    access: MappingsAccess,
) -> EffectiveProviderGroupMappings:
    await access.ensure_ready()
    return await access.service.get(access.actor)


@router.patch("")
async def patch_provider_group_mappings(
    body: UpdateProviderGroupMappings,
    access: MappingsAccess,
) -> EffectiveProviderGroupMappings:
    await access.ensure_ready()
    outcome = await access.service.update(access.actor, body)
    if isinstance(outcome, ProviderGroupMappingsRevisionConflict):
        raise HTTPException(
            status_code=409, detail={"code": "provider_group_mappings_revision_conflict"}
        )
    if isinstance(outcome, UnregisteredMappingGroups | InvalidProviderGroupMappingsEdit):
        raise _indexed_error(outcome)
    return outcome


def _indexed_error(outcome: UnregisteredMappingGroups | InvalidProviderGroupMappingsEdit) -> HTTPException:
    if isinstance(outcome, UnregisteredMappingGroups):
        kind, suffix = "unregistered_group", ["group_id"]
        message = "Mapping target group is not registered"
    else:
        kind, suffix = outcome.reason, []
        message = {
            "already_mapped": "Remove this existing pair from the additions",
            "not_mapped": "Only existing pairs can be removed",
        }[outcome.reason]
    return HTTPException(
        status_code=422,
        detail=[
            {"loc": ["body", outcome.field, index, *suffix], "type": kind, "msg": message}
            for index in outcome.indexes
        ],
    )
