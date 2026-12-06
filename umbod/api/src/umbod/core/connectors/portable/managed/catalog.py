from collections.abc import Mapping
from uuid import UUID

from .catalog_models import (
    ConfigurationCheckResult,
    ConfigurationFieldRejection,
    ManagedConfigurationField,
    ManagedConfigurationFieldRejected,
    ManagedConfigurationRejected,
    ManagedConnectorConfiguration,
    ManagedConnectorSummary,
    ManagedToolInventory,
    SavedConfiguration,
    UnknownConfigurationFields,
)
from .ports import ManagedConnectorCatalogStore


class PortableConnectorCatalog:
    def __init__(self, store: ManagedConnectorCatalogStore) -> None:
        self._store = store

    async def list_connectors(self) -> tuple[ManagedConnectorSummary, ...]:
        return await self._store.list_connectors()

    async def require_connector(self, connector_id: UUID) -> None:
        await self._store.require_connector(connector_id)

    async def read_tool_inventory(self, connector_id: UUID) -> ManagedToolInventory:
        return await self._store.read_tool_inventory(connector_id)

    async def read_configuration(
        self, connector_id: UUID
    ) -> ManagedConnectorConfiguration:
        return await self._store.read_configuration(connector_id)

    async def read_active_revision_id(self, connector_id: UUID) -> UUID:
        return await self._store.read_active_revision_id(connector_id)

    async def replace_configuration(
        self, connector_id: UUID, values: Mapping[str, object],
    ) -> ManagedConnectorConfiguration:
        return await self._store.replace_configuration(connector_id, values)


def validate_configuration(
    fields: tuple[ManagedConfigurationField, ...],
    values: Mapping[str, object],
) -> SavedConfiguration:
    result = check_configuration(fields, values)
    if isinstance(result, SavedConfiguration):
        return result
    raise configuration_rejection_error(result)


def configuration_rejection_error(
    rejection: ConfigurationFieldRejection | UnknownConfigurationFields,
) -> ManagedConfigurationRejected:
    if isinstance(rejection, ConfigurationFieldRejection):
        return ManagedConfigurationFieldRejected(rejection.code, rejection.field_name)
    return ManagedConfigurationRejected("unknown_field")


def check_configuration(
    fields: tuple[ManagedConfigurationField, ...],
    values: Mapping[str, object],
) -> ConfigurationCheckResult:
    if values.keys() - {field.name for field in fields}:
        return UnknownConfigurationFields()
    checked: dict[str, str] = {}
    for field in fields:
        if field.name not in values:
            if field.required:
                return ConfigurationFieldRejection("required_field", field.name)
            continue
        result = _check_value(field, values[field.name])
        if isinstance(result, ConfigurationFieldRejection):
            return result
        checked[field.name] = result
    return SavedConfiguration(checked)


def _check_value(field: ManagedConfigurationField, value: object) -> str | ConfigurationFieldRejection:
    if not isinstance(value, str):
        return ConfigurationFieldRejection("invalid_type", field.name)
    if not field.min_length <= len(value) <= field.max_length:
        return ConfigurationFieldRejection("invalid_length", field.name)
    if field.choices and value not in field.choices:
        return ConfigurationFieldRejection("invalid_choice", field.name)
    if "\r" in value or "\n" in value:
        return ConfigurationFieldRejection("invalid_value", field.name)
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return ConfigurationFieldRejection("invalid_value", field.name)
    return value
