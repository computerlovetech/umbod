from umbod.core.persistence import Database

from .models import (
    EditProviderGroupMappings,
    EffectiveProviderGroupMappings,
    InvalidProviderGroupMappingsEdit,
    PreparedMappingReset,
    ProviderGroupMapping,
    ProviderGroupMappings,
    ProviderGroupMappingsChange,
    ProviderGroupMappingsRevisionConflict,
    ProviderGroupMappingsUpdateResult,
    ResetProviderGroupMappings,
    SetProviderGroupMappings,
    UnregisteredMappingGroups,
)
from .service import ProviderGroupMappingsService
from .store import (
    DatabaseProviderGroupMappingsStore,
    prepare_mapping_reset_in_session,
    read_saved_provider_group_mappings,
    reset_prepared_mappings_in_session,
)

__all__ = [
    "EditProviderGroupMappings",
    "EffectiveProviderGroupMappings",
    "InvalidProviderGroupMappingsEdit",
    "PreparedMappingReset",
    "ProviderGroupMapping",
    "ProviderGroupMappings",
    "ProviderGroupMappingsChange",
    "ProviderGroupMappingsRevisionConflict",
    "ProviderGroupMappingsService",
    "ProviderGroupMappingsUpdateResult",
    "ResetProviderGroupMappings",
    "SetProviderGroupMappings",
    "UnregisteredMappingGroups",
    "create_provider_group_mappings_service",
    "prepare_mapping_reset_in_session",
    "read_saved_provider_group_mappings",
    "reset_prepared_mappings_in_session",
]


def create_provider_group_mappings_service(
    database: Database,
) -> ProviderGroupMappingsService:
    return ProviderGroupMappingsService(DatabaseProviderGroupMappingsStore(database))
