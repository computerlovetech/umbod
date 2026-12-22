from dataclasses import dataclass
from typing import Annotated, Literal, Self

from pydantic import UUID4, AfterValidator, ConfigDict, Field, StrictStr, model_validator
from pydantic_core import PydanticCustomError

from umbod.proxies import Model

from ..models import SettingsSource


def _validate_mapping_value(value: str) -> str:
    if not value.strip():
        raise ValueError("Mapping values must not be blank")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Mapping values must be valid Unicode") from None
    return value


type MappingValue = Annotated[
    StrictStr,
    AfterValidator(_validate_mapping_value),
    Field(description="Exact nonblank UTF-8 string. Case and whitespace are significant; no trimming."),
]


class ProviderGroupMapping(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    external_value: MappingValue
    group_id: MappingValue


def _validate_mappings(
    mappings: tuple[ProviderGroupMapping, ...],
) -> tuple[ProviderGroupMapping, ...]:
    if len(set(mappings)) != len(mappings):
        raise PydanticCustomError("duplicate_provider_group_mapping", "Duplicate provider group mappings")
    return mappings


type ProviderGroupMappings = Annotated[
    tuple[ProviderGroupMapping, ...], AfterValidator(_validate_mappings), Field(json_schema_extra={"uniqueItems": True})
]


type ProviderGroupMappingsRevision = Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")]


class _GuardedCommand(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    expected_revision: ProviderGroupMappingsRevision = Field(description="Revision of the reviewed snapshot.")


class SetProviderGroupMappings(_GuardedCommand):
    operation: Literal["set"]
    mappings: ProviderGroupMappings = Field(description="Replace all pairs in order; [] saves an empty override.")


class EditProviderGroupMappings(_GuardedCommand):
    operation: Literal["edit"]
    add: ProviderGroupMappings = Field(default=(), description="Append new pairs in order. No overlap with remove.")
    remove: ProviderGroupMappings = Field(
        default=(), description="Remove existing pairs. Supply at least one pair across add and remove."
    )

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        if not self.add and not self.remove:
            raise PydanticCustomError(
                "empty_provider_group_mappings_edit", "Supply at least one pair to add or remove"
            )
        if not set(self.add).isdisjoint(self.remove):
            raise PydanticCustomError(
                "overlapping_provider_group_mappings", "A pair cannot be both added and removed"
            )
        return self


class ResetProviderGroupMappings(_GuardedCommand):
    operation: Literal["reset"]


ProviderGroupMappingsChange = Annotated[
    SetProviderGroupMappings | EditProviderGroupMappings, Field(discriminator="operation")
]


@dataclass(frozen=True, slots=True)
class ProviderGroupMappingsRevisionConflict:
    pass


@dataclass(frozen=True, slots=True)
class UnregisteredMappingGroups:
    indexes: tuple[int, ...]
    field: Literal["mappings", "add"]


@dataclass(frozen=True, slots=True)
class InvalidProviderGroupMappingsEdit:
    field: Literal["add", "remove"]
    indexes: tuple[int, ...]
    reason: Literal["already_mapped", "not_mapped"]


class EffectiveProviderGroupMappings(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mappings: ProviderGroupMappings
    revision: ProviderGroupMappingsRevision
    source: Literal[SettingsSource.BUILT_IN_DEFAULT, SettingsSource.ADMIN_OVERRIDE]


class PreparedMappingReset(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)

    override: EffectiveProviderGroupMappings
    generation: UUID4 | Literal["legacy"]


type ProviderGroupMappingsUpdateResult = (
    EffectiveProviderGroupMappings
    | ProviderGroupMappingsRevisionConflict
    | UnregisteredMappingGroups
    | InvalidProviderGroupMappingsEdit
)
