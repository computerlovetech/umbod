from json import loads
from typing import Any

from umbod_sdk.connectors.api.settings import (
    MAX_CONFIGURATION_VALUE_LENGTH,
    validate_settings_schema,
)

from ..contracts import SdkManifest
from ..draft_validation.models import ValidatedManifestSnapshot, validated_manifest_snapshot
from ..ports import SdkExecutionError
from ..validation import json_snapshot, read_manifest
from .capabilities import ManagedCapabilities
from .catalog_models import ManagedConfigurationField
from .inventory_registry import MANAGED_TARGETS
from .models import InactiveConnectorSnapshot
from .target_inventory import TargetInventory

_MAX_CONFIGURATION_SCHEMA_BYTES = 16 * 1024
_MAX_LABEL_LENGTH = 120


class UnsupportedManagedConfiguration(ValueError):
    pass


class UnsupportedManagedManifest(ValueError):
    pass


def supports_managed_manifest(manifest: ValidatedManifestSnapshot | SdkManifest) -> bool:
    try:
        snapshot = manifest if isinstance(manifest, ValidatedManifestSnapshot) else validated_manifest_snapshot(read_manifest(manifest))
        _supported_capabilities(snapshot)
        return True
    except (ValueError, SdkExecutionError):
        return False


def _supported_capabilities(manifest: ValidatedManifestSnapshot) -> ManagedCapabilities:
    capabilities = ManagedCapabilities.from_manifest(manifest)
    if (
        manifest.manifest_version != (3 if manifest.has_extended_features else 2)
        or manifest.configuration_check_handler_id != "configuration_check"
        or (manifest.connection_test and manifest.connection_test not in manifest.http_operations)
        or not capabilities.supported
    ):
        raise UnsupportedManagedManifest()
    return capabilities


def check_managed_manifest_metadata(manifest: ValidatedManifestSnapshot) -> tuple[ManagedCapabilities, TargetInventory]:
    if not (
        _valid_display_text(manifest.connector_id, 100)
        and _valid_display_text(manifest.display_name, _MAX_LABEL_LENGTH)
        and _valid_display_text(manifest.description, 1024)
    ):
        raise UnsupportedManagedManifest()
    try:
        return _supported_capabilities(manifest), MANAGED_TARGETS.project(manifest)
    except ValueError:
        raise UnsupportedManagedManifest() from None


def inactive_connector_snapshot(manifest: ValidatedManifestSnapshot) -> InactiveConnectorSnapshot:
    capabilities, targets = check_managed_manifest_metadata(manifest)
    return InactiveConnectorSnapshot(
        declared_connector_id=manifest.connector_id,
        display_name=manifest.display_name,
        description=manifest.description,
        configuration_schema_json=normalize_configuration_schema(manifest.configuration_schema_json),
        capabilities=capabilities,
        capability_description=manifest.capability_description,
        targets=targets,
    )


def pinned_configuration_fields(raw_json: str) -> tuple[ManagedConfigurationField, ...]:
    schema = _read_configuration_schema(raw_json)
    required = set(schema.get("required", []))
    return tuple(
        ManagedConfigurationField(
            name=name,
            label=field.get("title", name),
            required=name in required,
            type=field["type"],
            choices=tuple(field.get("enum", [])),
            min_length=field.get("minLength", 0) if field["type"] == "string" else None,
            max_length=field.get("maxLength", MAX_CONFIGURATION_VALUE_LENGTH) if field["type"] == "string" else None,
            minimum=field.get("minimum"),
            maximum=field.get("maximum"),
        )
        for name, field in schema["properties"].items()
    )


def normalize_configuration_schema(raw_json: str) -> str:
    return json_snapshot(_read_configuration_schema(raw_json))


def _read_configuration_schema(raw_json: str) -> dict[str, Any]:
    try:
        if len(raw_json) > _MAX_CONFIGURATION_SCHEMA_BYTES:
            raise UnsupportedManagedConfiguration()
        schema = loads(raw_json)
        validate_settings_schema(schema)
        for definition in schema["properties"].values():
            if definition.get("maxLength") == MAX_CONFIGURATION_VALUE_LENGTH:
                del definition["maxLength"]
        return schema
    except (ValueError, RecursionError):
        raise UnsupportedManagedConfiguration() from None


def _valid_display_text(value: str, maximum: int) -> bool:
    return bool(value.strip()) and len(value) <= maximum and value.isprintable()
