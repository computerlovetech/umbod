from typing import Any, Literal

from pydantic import ConfigDict, Field

from umbod.core.configuration.models import ConnectorConfigurationField
from umbod.core.connectors.native.models import (
    NonEmptyString,
)
from umbod.proxies import Model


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

    configuration: dict[str, Any] = Field(default_factory=dict, repr=False)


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
]
