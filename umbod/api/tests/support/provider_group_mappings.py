from umbod.core.system_settings.provider_group_mappings import (
    EffectiveProviderGroupMappings,
    ProviderGroupMappings,
    ProviderGroupMappingsService,
    ResetProviderGroupMappings,
    SetProviderGroupMappings,
)

_ADMIN = "administrator"


async def set_mappings(
    service: ProviderGroupMappingsService, mappings: ProviderGroupMappings
) -> EffectiveProviderGroupMappings:
    current = await service.get(_ADMIN)
    result = await service.update(
        _ADMIN, SetProviderGroupMappings(operation="set", expected_revision=current.revision, mappings=mappings)
    )
    assert isinstance(result, EffectiveProviderGroupMappings)
    return result


async def reset_mappings(service: ProviderGroupMappingsService, saved: EffectiveProviderGroupMappings) -> None:
    result = await service.update(
        _ADMIN, ResetProviderGroupMappings(operation="reset", expected_revision=saved.revision)
    )
    assert isinstance(result, EffectiveProviderGroupMappings)
