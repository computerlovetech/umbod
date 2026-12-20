from umbod.core.persistence import Database

from .models import (
    EditProviderGroupMappings,
    EffectiveProviderGroupMappings,
    InvalidProviderGroupMappingsEdit,
    ProviderGroupMapping,
    ProviderGroupMappings,
    ProviderGroupMappingsChange,
    ProviderGroupMappingsRevisionConflict,
    ProviderGroupMappingsUpdateResult,
    ResetProviderGroupMappings,
    SetProviderGroupMappings,
    UnregisteredMappingGroups,
    UpdateProviderGroupMappings,
)
from .service import ProviderGroupMappingsService
from .store import (
    DatabaseProviderGroupMappingsStore,
    read_saved_provider_group_mappings,
)

__all__ = [
    "EditProviderGroupMappings",
    "EffectiveProviderGroupMappings",
    "InvalidProviderGroupMappingsEdit",
    "ProviderGroupMapping",
    "ProviderGroupMappings",
    "ProviderGroupMappingsChange",
    "ProviderGroupMappingsRevisionConflict",
    "ProviderGroupMappingsService",
    "ProviderGroupMappingsUpdateResult",
    "ResetProviderGroupMappings",
    "SetProviderGroupMappings",
    "UnregisteredMappingGroups",
    "UpdateProviderGroupMappings",
    "create_provider_group_mappings_service",
    "read_saved_provider_group_mappings",
]


def create_provider_group_mappings_service(
    database: Database,
) -> ProviderGroupMappingsService:
    return ProviderGroupMappingsService(DatabaseProviderGroupMappingsStore(database))
