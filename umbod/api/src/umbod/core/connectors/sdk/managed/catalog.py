from collections.abc import Mapping
from uuid import UUID

from umbod_sdk.connectors.api.settings import MAX_CONFIGURATION_VALUE_LENGTH, validate_settings

from ..settings import SettingValue

from .catalog_models import (
    ConfigurationCheckResult,
    ConfigurationFieldRejection,
    ConfigurationFieldRejectionCode,
    ManagedConfigurationField,
    ManagedConnectorConfiguration,
    ManagedConnectorSummary,
    ManagedInventory,
    SavedConfiguration,
    UnknownConfigurationFields,
)
from .ports import ManagedConnectorCatalogStore


class SdkConnectorCatalog:
    def __init__(self, store: ManagedConnectorCatalogStore) -> None:
        self._store = store

    async def list_connectors(self) -> tuple[ManagedConnectorSummary, ...]:
        return await self._store.list_connectors()

    async def read_summary(self, connector_id: UUID) -> ManagedConnectorSummary:
        return await self._store.read_summary(connector_id)

    async def require_connector(self, connector_id: UUID) -> None:
        await self._store.require_connector(connector_id)

    async def read_inventory(self, connector_id: UUID) -> ManagedInventory:
        return await self._store.read_inventory(connector_id)

    async def read_configuration(
        self, connector_id: UUID
    ) -> ManagedConnectorConfiguration:
        return await self._store.read_configuration(connector_id)

    async def read_active_revision_id(self, connector_id: UUID) -> UUID:
        return await self._store.read_active_revision_id(connector_id)


def check_configuration(
    fields: tuple[ManagedConfigurationField, ...],
    values: Mapping[str, object],
) -> ConfigurationCheckResult:
    if values.keys() - {field.name for field in fields}:
        return UnknownConfigurationFields()
    checked: dict[str, SettingValue] = {}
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


def _check_value(field: ManagedConfigurationField, value: object) -> SettingValue | ConfigurationFieldRejection:
    schema = {"type": "object", "properties": {field.name: _constraints(field)}, "additionalProperties": False}
    try:
        validate_settings(schema, {field.name: value})
    except ValueError:
        return ConfigurationFieldRejection(_invalid_code(field, value), field.name)
    if isinstance(value, str):
        if "\r" in value or "\n" in value:
            return ConfigurationFieldRejection("invalid_value", field.name)
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return ConfigurationFieldRejection("invalid_value", field.name)
    if not isinstance(value, (str, int, float)):
        return ConfigurationFieldRejection("invalid_type", field.name)
    return value


def _constraints(field: ManagedConfigurationField) -> dict[str, object]:
    definition: dict[str, object] = {"type": field.type}
    if field.min_length not in (None, 0):
        definition["minLength"] = field.min_length
    if field.max_length not in (None, MAX_CONFIGURATION_VALUE_LENGTH):
        definition["maxLength"] = field.max_length
    if field.minimum is not None:
        definition["minimum"] = field.minimum
    if field.maximum is not None:
        definition["maximum"] = field.maximum
    if field.choices:
        definition["enum"] = list(field.choices)
    return definition


def _invalid_code(field: ManagedConfigurationField, value: object) -> ConfigurationFieldRejectionCode:
    if field.type == "string" and isinstance(value, str):
        if field.min_length is not None and field.max_length is not None and not field.min_length <= len(value) <= field.max_length:
            return "invalid_length"
        return "invalid_choice"
    if field.type == "boolean" and type(value) is bool:
        return "invalid_choice"
    if field.type in ("number", "integer") and (type(value) is int or field.type == "number" and type(value) is float):
        return "invalid_choice" if field.choices else "invalid_value"
    return "invalid_type"
