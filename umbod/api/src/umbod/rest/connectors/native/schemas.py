from typing import Any, Literal

from pydantic import ConfigDict, Field

from umbod.core.configuration.models import ConnectorConfigurationField
from umbod.core.connectors.native.models import (
    NonEmptyString,
)
from umbod.proxies import Model
from umbod.rest.connectors.schemas import (
    ConnectorPublicationResponse,
    ConnectorPublicationStatus,
)


class ConnectorListExtensionResponse(Model):
    source: Literal["built-in", "user-supplied"]


class ConnectorListItemResponse(Model):
    id: NonEmptyString
    display_name: NonEmptyString
    description: NonEmptyString
    icon_data_url: str | None = Field(default=None, exclude_if=lambda value: value is None)
    extension: ConnectorListExtensionResponse
    publication_status: ConnectorPublicationStatus
    available_actions: list[Literal["configure", "publish", "unpublish"]]


class ConnectorListResponse(Model):
    connectors: list[ConnectorListItemResponse]


class ConnectorConfigurationConnectorSummary(Model):
    id: NonEmptyString
    display_name: NonEmptyString


class ConnectorConfigurationSchemaResponse(Model):
    fields: list[ConnectorConfigurationField]


class ConnectorConfigurationPageResponse(Model):
    connector: ConnectorConfigurationConnectorSummary
    schema_: ConnectorConfigurationSchemaResponse = Field(alias="schema")
    configuration: dict[str, Any] | None


class ConnectorConfigurationSaveRequest(Model):
    model_config = ConfigDict(extra="forbid")

    configuration: dict[str, Any] = Field(default_factory=dict)


class ConnectorConfigurationSaveResponse(Model):
    connector_id: NonEmptyString
    status: Literal["configured"]
    configuration: dict[str, Any]


__all__ = [
    "ConnectorConfigurationConnectorSummary",
    "ConnectorConfigurationPageResponse",
    "ConnectorConfigurationSaveRequest",
    "ConnectorConfigurationSaveResponse",
    "ConnectorConfigurationSchemaResponse",
    "ConnectorListExtensionResponse",
    "ConnectorListItemResponse",
    "ConnectorListResponse",
    "ConnectorPublicationResponse",
]
