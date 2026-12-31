from umbod.core.administrator.action_reviews import (
    MappingResetReview,
    ReviewActor,
    ReviewDecision,
    create_action_reviews,
)
from umbod.core.group_grants.registry import DEFAULT_TARGET_REGISTRY
from umbod.core.persistence import Database
from umbod.core.system_settings.provider_group_mappings import (
    EffectiveProviderGroupMappings,
    ProviderGroupMappings,
    ProviderGroupMappingsService,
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


async def reset_mappings(database: Database, saved: EffectiveProviderGroupMappings) -> None:
    reviews = create_action_reviews(database, registry=DEFAULT_TARGET_REGISTRY)
    actor = ReviewActor(_ADMIN, "issuer")
    pending = await reviews.prepare_workspace_mapping_reset(saved.revision, actor)
    assert isinstance(pending, MappingResetReview) and pending.target == saved
    result = await reviews.decide_gui(
        pending.interaction_id, actor, ReviewDecision.APPROVE, operation="reset_provider_group_mappings",
    )
    assert isinstance(result, MappingResetReview) and result.status == "completed"
