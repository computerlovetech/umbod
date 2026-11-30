from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, WithJsonSchema

from umbod.core.connectors.portable.draft_validation.models import PortableToolDescription
from umbod.proxies import Model
from umbod.core.connectors.portable.managed.catalog_models import (
    ManagedConfigurationField,
    ManagedConnectorConfiguration,
    ManagedConnectorSummary,
    ManagedToolInventory,
    ManagedToolInventoryAvailable,
    ManagedToolInventoryKeysOnly,
    SavedConfiguration,
)
from umbod.core.connectors.portable.managed.configuration_schema import (
    MAX_CONFIGURATION_FIELDS,
)


class ApplyRevisionInput(Model):
    model_config = ConfigDict(extra="forbid", strict=True)

    candidate_revision_id: UUID = Field(strict=False)
    expected_active_revision_id: UUID = Field(strict=False)


class ActiveRevisionResponse(Model):
    active_revision_id: UUID


class ConnectorList(Model):
    connectors: tuple[ManagedConnectorSummary, ...]


class AvailableToolsResponse(Model):
    status: Literal["available"]
    tools: tuple[PortableToolDescription, ...]


class KeysOnlyToolsResponse(Model):
    status: Literal["keys_only"]
    tool_keys: tuple[str, ...]


class UnavailableToolsResponse(Model):
    status: Literal["unavailable"]


type ConnectorToolsResponse = Annotated[
    AvailableToolsResponse | KeysOnlyToolsResponse | UnavailableToolsResponse,
    Field(discriminator="status"),
]


def tool_inventory_response(inventory: ManagedToolInventory) -> ConnectorToolsResponse:
    if isinstance(inventory, ManagedToolInventoryAvailable):
        return AvailableToolsResponse(status="available", tools=inventory.tools)
    if isinstance(inventory, ManagedToolInventoryKeysOnly):
        return KeysOnlyToolsResponse(status="keys_only", tool_keys=inventory.tool_keys)
    return UnavailableToolsResponse(status="unavailable")


class _ConnectorWithFields(Model):
    connector: ManagedConnectorSummary
    fields: tuple[ManagedConfigurationField, ...]


class SavedConnectorConfigurationResponse(_ConnectorWithFields):
    configuration: dict[str, str] = Field(repr=False)


class UnconfiguredConnectorResponse(_ConnectorWithFields):
    configuration: Literal[None]


type ConnectorConfigurationResponse = (
    SavedConnectorConfigurationResponse | UnconfiguredConnectorResponse
)


def configuration_response(
    managed: ManagedConnectorConfiguration,
) -> ConnectorConfigurationResponse:
    saved = managed.configuration
    if isinstance(saved, SavedConfiguration):
        return SavedConnectorConfigurationResponse(
            connector=managed.connector,
            fields=managed.fields,
            configuration=saved.values,
        )
    return UnconfiguredConnectorResponse(
        connector=managed.connector, fields=managed.fields, configuration=None
    )


class ConfigurationInput(Model):
    model_config = ConfigDict(extra="forbid", strict=True)

    configuration: Annotated[
        dict[str, Annotated[object, WithJsonSchema({"type": "string"})]],
        Field(max_length=MAX_CONFIGURATION_FIELDS, repr=False),
    ]
