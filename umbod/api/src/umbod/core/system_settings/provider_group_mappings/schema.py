from typing import Literal, cast

from pydantic import UUID4, ConfigDict, RootModel

from umbod.proxies import Model
from umbod.core.persistence import (
    Field,
    IntegerCodec,
    KeyCodec,
    PydanticJsonCodec,
    RowCodec,
    Table,
    TableIdentity,
)

from .models import ProviderGroupMappings


class MappingOverride(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    generation: UUID4
    mappings: ProviderGroupMappings


class StoredProviderGroupMappings(RootModel[MappingOverride | ProviderGroupMappings]):
    model_config = ConfigDict(frozen=True)

    @property
    def mappings(self) -> ProviderGroupMappings:
        return self.root.mappings if isinstance(self.root, MappingOverride) else self.root

    @property
    def generation(self) -> UUID4 | Literal["legacy"]:
        return self.root.generation if isinstance(self.root, MappingOverride) else "legacy"


class ProviderGroupMappingsKey(Model):
    singleton: int


class ProviderGroupMappingsRow(ProviderGroupMappingsKey):
    settings: StoredProviderGroupMappings


MAPPINGS_IDENTITY = TableIdentity("provider_group_mapping_settings")
MAPPINGS_KEY = Field[ProviderGroupMappingsRow, int](
    MAPPINGS_IDENTITY, "singleton", IntegerCodec()
)
MAPPINGS_VALUE = Field[ProviderGroupMappingsRow, StoredProviderGroupMappings](
    MAPPINGS_IDENTITY, "settings", PydanticJsonCodec(StoredProviderGroupMappings)
)
PROVIDER_GROUP_MAPPINGS_TABLE = Table(
    MAPPINGS_IDENTITY,
    RowCodec(
        ProviderGroupMappingsRow,
        cast(
            tuple[Field[ProviderGroupMappingsRow, object], ...],
            (MAPPINGS_KEY, MAPPINGS_VALUE),
        ),
    ),
    KeyCodec(
        ProviderGroupMappingsKey,
        cast(tuple[Field[ProviderGroupMappingsRow, object], ...], (MAPPINGS_KEY,)),
    ),
)
