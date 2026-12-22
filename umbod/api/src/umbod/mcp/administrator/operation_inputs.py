from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from umbod.core.connectors.downstream_mcp.personal.tools.activation import PersonalToolActivation
from umbod.core.skills.configuration import ConfigurationVersion
from umbod.core.tool_exposure import InternalProvider, ProviderExposure
from umbod.proxies import Model


class OperationInput(Model):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SavedSource(OperationInput):
    source_id: UUID = Field(description="Exact saved source UUID from list_skill_sources.")


class VersionedSource(SavedSource):
    expected_configuration_version: ConfigurationVersion = Field(description="Current source.configuration_version from read_skill_source.")


class ReadInternalExposure(OperationInput):
    operation: Literal["read_internal_tool_exposure"] = Field(
        description="Inspect the exposure mode and group overrides for one built-in tool provider."
    )
    provider: InternalProvider = Field(description="Built-in provider, not a connector ID.")


class UpdateInternalExposure(OperationInput):
    operation: Literal["update_internal_tool_exposure"] = Field(
        description="Replace a built-in provider's group overrides without changing permissions or enabling the feature."
    )
    provider: InternalProvider = Field(description="Provider inspected with read_internal_tool_exposure.")
    expected_revision: int = Field(strict=True, ge=0, description="Current revision from read_internal_tool_exposure.")
    policy: ProviderExposure = Field(
        description="Keep the deployment mode returned by inspection and replace all group overrides. "
        "Use exact registered group IDs. Direct takes precedence over Deferred, then Code Mode."
    )


class ReadPersonalTools(OperationInput):
    operation: Literal["read_personal_tools"] = Field(
        description="Review discovered contracts, availability, activation and the current policy revision without owner details."
    )
    connector_id: str = Field(min_length=1, description="Exact connector_id from list_connectors with authorization_mode personal.")


class UpdatePersonalTools(OperationInput):
    operation: Literal["update_personal_tools"] = Field(
        description="Activate or deactivate specific personal tool revisions. Does not grant connector or tool access."
    )
    connector_id: str = Field(min_length=1, description="Personal connector_id used for read_personal_tools.")
    expected_revision: str = Field(min_length=1, max_length=128, description="Exact revision returned by read_personal_tools.")
    operations: tuple[PersonalToolActivation, ...] = Field(
        min_length=1, max_length=256,
        description="One change per tool name. Use contract.identity.downstream_name as capability_key and the candidate fingerprint. "
        "Enable an available revision to replace the previous one, or disable the approved revision. Omitted tools stay unchanged.",
    )
