from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import ConfigDict

from umbod.proxies import Model
from umbod.core.system_settings.provider_group_mappings import (
    EffectiveProviderGroupMappings,
    ProviderGroupMappings,
    ProviderGroupMappingsService,
    UnregisteredMappingGroups,
)

from .dependencies import AuthorizedSettings, get_authorized_provider_group_mappings
from .route_policy import SystemSettingsRoute

router = APIRouter(prefix="/provider-group-mappings", route_class=SystemSettingsRoute)
MappingsAccess = Annotated[
    AuthorizedSettings[ProviderGroupMappingsService],
    Depends(get_authorized_provider_group_mappings),
]


class SetProviderGroupMappings(Model):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["set"]
    mappings: ProviderGroupMappings


class ResetProviderGroupMappings(Model):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["reset"]


@router.get("")
async def get_provider_group_mappings(
    access: MappingsAccess,
) -> EffectiveProviderGroupMappings:
    await access.ensure_ready()
    return await access.service.get(access.actor)


@router.patch("")
async def patch_provider_group_mappings(
    body: Annotated[
        SetProviderGroupMappings | ResetProviderGroupMappings,
        Body(discriminator="operation"),
    ],
    access: MappingsAccess,
) -> EffectiveProviderGroupMappings:
    await access.ensure_ready()
    if isinstance(body, ResetProviderGroupMappings):
        return await access.service.reset(access.actor)
    outcome = await access.service.replace(access.actor, body.mappings)
    if isinstance(outcome, UnregisteredMappingGroups):
        raise HTTPException(
            status_code=422,
            detail=[
                {
                    "loc": ["body", "mappings", index, "group_id"],
                    "type": "unregistered_group",
                    "msg": "Mapping target group is not registered",
                }
                for index in outcome.indexes
            ],
        )
    return outcome
